"""Pull paid WooCommerce or Shopify orders for owner review. Python 3.11+.

Example: python store_orders.py --store shopify --since 2026-11-01
The default reads only the store. --preview sends eligible orders to Joju for
validation. --submit queues validated orders. Neither mode issues an invoice.
"""

import argparse
import base64
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import os
import re
import ssl
import sys
import time
from urllib.parse import urlencode


SHOP_QUERY = """
query PaidOrders($query: String!, $after: String) {
  orders(first: 1, after: $after, sortKey: UPDATED_AT, query: $query) {
    pageInfo { hasNextPage endCursor }
    nodes {
      legacyResourceId name updatedAt displayFinancialStatus cancelledAt test edited
      currencyCode presentmentCurrencyCode taxesIncluded
      billingAddress { name company address1 address2 city zip countryCodeV2 }
      currentTotalPriceSet { ...Money } currentTotalTaxSet { ...Money }
      currentTotalAdditionalFeesSet { ...Money } currentTotalDutiesSet { ...Money }
      totalDiscountsSet { ...Money } totalTipReceivedSet { ...Money } totalRefundedSet { ...Money }
      lineItems(first: 40) {
        pageInfo { hasNextPage }
        nodes { name quantity currentQuantity isGiftCard originalUnitPriceSet { ...Money }
                taxLines { ...Tax } }
      }
      shippingLines(first: 5) {
        pageInfo { hasNextPage }
        nodes { title isRemoved originalPriceSet { ...Money } taxLines { ...Tax } }
      }
    }
  }
}
fragment Money on MoneyBag { shopMoney { amount currencyCode } }
fragment Tax on TaxLine { ratePercentage priceSet { ...Money } }
"""


class SyncError(Exception):
    """Safe to display. Never include raw HTTP responses or credentials."""


class Review(Exception):
    """Skip an unsupported order without posting it."""


def call(host, path, headers, payload=None):
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        headers = {**headers, "Content-Type": "application/json"}
    with closing(HTTPSConnection(host, context=ssl.create_default_context(), timeout=45)) as conn:
        conn.request("GET" if body is None else "POST", path, body, headers)
        r = conn.getresponse()
        if host == "joju.invalid" and r.status in {409, 413, 422}:
            raise Review(f"Joju HTTP {r.status}, check existing requests or order details")
        if r.status not in (200, 201):
            raise SyncError(f"HTTP {r.status}. Check credentials, permissions and rate limits before retrying.")
        raw = r.read(8 * 1024**2 + 1)
        if len(raw) > 8 * 1024**2:
            raise SyncError("Response too large. Review the store data.")
        return json.loads(raw, parse_float=Decimal)


def secret(name):
    value = os.environ.get(name, "")
    if not value or re.search(r"[\r\n]", value):
        raise SyncError(f"Set {name} in the private task environment.")
    return value


def orders(platform, host, since):
    """Bound each run. Repeat with overlapping dates to catch recent updates."""
    after = None
    if platform == "woo":
        credentials = (secret("WOO_CONSUMER_KEY") + ":" + secret("WOO_CONSUMER_SECRET")).encode()
        headers = {"Authorization": "Basic " + base64.b64encode(credentials).decode()}
    else:
        headers = {"X-Shopify-Access-Token": secret("SHOPIFY_ACCESS_TOKEN")}
    pages = 25 if platform == "woo" else 100
    for page in range(1, pages + 1):
        if platform == "woo":
            query = urlencode({"modified_after": since, "dates_are_gmt": "true", "page": page,
                               "per_page": 20, "orderby": "modified", "order": "asc"})
            rows = call(host, "/wp-json/wc/v3/orders?" + query, headers)
            if not isinstance(rows, list):
                raise SyncError("Unexpected WooCommerce response.")
            for row in rows:
                if row["status"] in ("processing", "completed") and row.get("date_paid_gmt"):
                    yield row
            if len(rows) < 20:
                return
        else:
            data = call(host, "/admin/api/2026-10/graphql.json", headers, {
                "query": SHOP_QUERY,
                "variables": {"after": after, "query": f"financial_status:paid updated_at:>='{since}'"},
            })
            if data.get("errors"):
                raise SyncError("Shopify returned GraphQL errors. Check order access and rate limits.")
            result = data["data"]["orders"]
            for row in result["nodes"]:
                if row["displayFinancialStatus"] == "PAID":
                    yield row
            info = result["pageInfo"]
            if not info["hasNextPage"]:
                return
            if not info["endCursor"] or info["endCursor"] == after:
                raise SyncError("Shopify pagination did not advance.")
            after = info["endCursor"]
            cost = data.get("extensions", {}).get("cost", {})
            capacity = cost.get("throttleStatus", {})
            remaining = int(capacity.get("currentlyAvailable", 0))
            rate = max(1, int(capacity.get("restoreRate", 100)))
            time.sleep(max(1, (int(cost.get("requestedQueryCost", 350)) - remaining) / rate))
    raise SyncError("Batch reached the page limit. Review store volume and narrow the date window.")


def amount(raw):
    if not re.fullmatch(r"\d{1,15}(\.\d{1,12})?", str(raw)):
        raise Review("unexpected money or rate")
    return Decimal(raw)


def number(value):
    return format(value.normalize(), "f")


def clean(value):
    return " ".join((value or "").split())


def customer(address, name, country, city, postal_code):
    values = {"name": clean(name), "country": clean(country), "city": clean(city),
              "address": clean(address), "postal_code": clean(postal_code)}
    if not all(values.values()) or not re.fullmatch("[A-Z]{2}", values["country"]):
        raise Review("incomplete billing address")
    return values


def line(name, quantity, unit, rate, tax, inclusive):
    if (not clean(name) or type(quantity) is not int or not 1 <= quantity <= 999999999
            or unit != unit.quantize(Decimal("0.0001"))
            or rate > 100 or rate != rate.quantize(Decimal("0.001"))):
        raise Review("unsupported quantity, unit price or tax rate")
    # Check every tax line, not just the order total, before sending any details.
    base = unit * quantity
    computed = base * rate / (100 + rate if inclusive else 100)
    if computed.quantize(Decimal("0.01"), ROUND_HALF_UP) != tax:
        raise Review("line tax does not match the store")
    return {"name": clean(name), "price": number(unit), "quantity": str(quantity), "tax": number(rate)}


def woo(order):
    if (order["status"] not in ("processing", "completed") or not order["date_paid_gmt"]
            or order["refunds"] or order["fee_lines"] or order["coupon_lines"]
            or amount(order["discount_total"]) or amount(order["discount_tax"])):
        raise Review("unpaid, refunded, discounted or additional fees")
    billing = order["billing"]
    contact = customer(f"{billing['address_1'] or ''} {billing.get('address_2') or ''}",
                       billing.get("company") or f"{billing['first_name'] or ''} {billing['last_name'] or ''}",
                       billing["country"], billing["city"], billing["postcode"])
    rates = {}
    for tax in order["tax_lines"]:
        if tax["compound"] or tax["rate_id"] in rates:
            raise Review("unsupported compound or duplicate tax")
        rates[tax["rate_id"]] = amount(tax["rate_percent"])

    def entry(item, name, quantity):
        if len(item["taxes"]) > 1:
            raise Review("multiple rates on one item")
        rate = rates[item["taxes"][0]["id"]] if item["taxes"] else Decimal(0)
        total = amount(item["total"])
        if type(quantity) is not int or quantity < 1:
            raise Review("unsupported quantity")
        # WooCommerce REST line totals exclude tax, regardless of display mode.
        return line(name, quantity, total / quantity, rate, amount(item["total_tax"]), False)

    items = [entry(row, row["name"], row["quantity"]) for row in order["line_items"]]
    items.extend(entry(row, row["method_title"], 1) for row in order["shipping_lines"] if amount(row["total"]))
    return contact, items, False, amount(order["total"]), amount(order["total_tax"])


def shopify(order):
    currency = order["currencyCode"]

    def money(value):
        if value["shopMoney"]["currencyCode"] != currency:
            raise Review("mixed currency")
        return amount(value["shopMoney"]["amount"])

    if (order["displayFinancialStatus"] != "PAID" or order["cancelledAt"] or order["test"] or order["edited"]
            or order["presentmentCurrencyCode"] != currency or order["lineItems"]["pageInfo"]["hasNextPage"]
            or order["shippingLines"]["pageInfo"]["hasNextPage"] or money(order["totalRefundedSet"])
            or money(order["totalTipReceivedSet"]) or money(order["totalDiscountsSet"])
            or any(order[key] and money(order[key]) for key in ("currentTotalAdditionalFeesSet", "currentTotalDutiesSet"))):
        raise Review("payment, order edits, multiple currencies, extra charges, discounts or line limits")
    address = order["billingAddress"]
    contact = customer(f"{address['address1'] or ''} {address['address2'] or ''}",
                       address.get("company") or address["name"], address["countryCodeV2"],
                       address["city"], address["zip"])
    inclusive = order["taxesIncluded"]
    if type(inclusive) is not bool:
        raise Review("unknown tax mode")

    def entry(item, name, quantity, unit):
        if len(item["taxLines"]) > 1:
            raise Review("multiple rates on one item")
        rate = tax = Decimal(0)
        if item["taxLines"]:
            source = item["taxLines"][0]
            rate, tax = amount(source["ratePercentage"]), money(source["priceSet"])
        return line(name, quantity, unit, rate, tax, inclusive)

    items = []
    for row in order["lineItems"]["nodes"]:
        if row["isGiftCard"] or row["quantity"] != row["currentQuantity"]:
            raise Review("gift card or changed quantity")
        items.append(entry(row, row["name"], row["quantity"], money(row["originalUnitPriceSet"])))
    for row in order["shippingLines"]["nodes"]:
        if row["isRemoved"]:
            raise Review("shipping changed")
        value = money(row["originalPriceSet"])
        if value:
            items.append(entry(row, row["title"], 1, value))
    return contact, items, inclusive, money(order["currentTotalPriceSet"]), money(order["currentTotalTaxSet"])


def proposal(platform, order):
    currency = order["currency" if platform == "woo" else "currencyCode"]
    if currency not in ("CHF", "EUR", "USD", "GBP"):
        raise Review("unsupported currency")
    contact, items, inclusive, total, tax = (woo if platform == "woo" else shopify)(order)
    if not items or len(items) > 100 or total <= 0:
        raise Review("empty or oversized order")
    subtotal = sum(Decimal(item["price"]) * int(item["quantity"]) for item in items)
    if subtotal + (0 if inclusive else tax) != total:
        raise Review("order does not balance")
    label = "WooCommerce" if platform == "woo" else "Shopify"
    display = clean(order["number" if platform == "woo" else "name"])
    if not display or len(display) > 60:
        raise Review("invalid order number")
    return {"action": "invoice", "data": {
        "customer": contact, "items": items, "currency": currency, "tax_inclusive": inclusive,
        "reference": f"{label} {display} · PAID",
    }}, total, tax


def sync(platform, host, source, mode):
    headers = {} if mode == "local" else {"Authorization": "Bearer " + secret("JOJU_API_KEY")}
    identity = sha256(host.encode()).hexdigest()[:24]
    count = skipped = 0
    last = None
    for order in source:
        order_id = str(order.get("id" if platform == "woo" else "legacyResourceId", ""))
        if not re.fullmatch(r"[1-9]\d{0,24}", order_id):
            raise SyncError("Missing store order ID. Check the response format.")
        count += 1
        try:
            payload, total, tax = proposal(platform, order)
            if mode == "local":
                print(order_id, "eligible")
                continue
            if last is not None:
                time.sleep(max(0, last + 2.1 - time.monotonic()))
            last = time.monotonic()
            preview = call("joju.invalid", "/api/v1/assistant/preview", headers, payload)["preview"]
            if (preview["currency"] != payload["data"]["currency"]
                    or amount(preview["totals"]["total"]) != total or amount(preview["totals"]["tax"]) != tax):
                raise Review("Joju total or tax differs from the store")
            if mode == "preview":
                print(order_id, "validated")
                continue
            result = call("joju.invalid", "/api/v1/assistant/requests", {
                **headers, "Idempotency-Key": f"{platform}.{identity}.{order_id}",
            }, payload)
            print(order_id, "request", int(result["id"]), result["state"])
            if result["state"] in ("expired", "rejected"):
                skipped += 1
        except Review as exc:
            print(order_id, "review:", exc, file=sys.stderr)
            skipped += 1
        except (KeyError, TypeError, AttributeError, InvalidOperation, ValueError):
            print(order_id, "review a missing or unsupported field", file=sys.stderr)
            skipped += 1
    print(f"paid_orders={count} review={skipped}")
    return 2 if skipped else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, choices=("woo", "shopify"))
    period = parser.add_mutually_exclusive_group(required=True)
    period.add_argument("--since", type=date.fromisoformat, help="Orders updated since this UTC date.")
    period.add_argument("--days", type=int, choices=range(1, 61), metavar="1..60", help="Rolling UTC days.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="Send to Joju for amount checks without saving.")
    mode.add_argument("--submit", action="store_true", help="Queue requests for owner approval.")
    args = parser.parse_args(argv)
    try:
        host = secret("WOO_HOST" if args.store == "woo" else "SHOPIFY_HOST").lower()
        if (not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", host)
                or (args.store == "shopify" and not re.fullmatch(r"[a-z0-9-]+\.myshopify\.com", host))):
            raise SyncError("Provide the store hostname only. Shopify requires your .myshopify.com hostname.")
        day = args.since or (datetime.now(timezone.utc).date() - timedelta(days=args.days))
        start = datetime.combine(day, datetime.min.time())
        if args.store == "woo":
            start -= timedelta(seconds=1)  # WooCommerce's modified_after boundary is exclusive.
        source = orders(args.store, host, start.isoformat() + "Z")
        return sync(args.store, host, source, "submit" if args.submit else "preview" if args.preview else "local")
    except SyncError as exc:
        print(exc, file=sys.stderr)
    except (OSError, HTTPException, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        print("Sync stopped. Check store permissions, response and connectivity, then retry.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
