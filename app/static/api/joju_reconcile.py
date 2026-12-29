"""Joju local payment checks. See docs/BANK_CONNECTORS.md.

No credentials in arguments or files. A folder watcher only previews. Stripe
access is read-only. Even --submit only proposes entries for owner review.
"""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
from urllib.parse import urlencode
from zoneinfo import ZoneInfo


JOJU = "joju.invalid"
STRIPE = "api.stripe.com"
MAX_BYTES = 5 * 1024**2
MAX_REPLY = 32 * 1024**2
# Only supported currencies using two decimals in both services.
CODES = {"CHF", "EUR", "USD", "GBP", "CAD", "CZK", "DKK", "NOK", "PLN", "RON", "SEK"}


class CheckError(Exception):
    """Safe to print. Never echo untrusted response bodies or credential values."""


def _secret(name):
    token = os.environ.get(name, "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{15,512}", token):
        raise CheckError(f"Set {name} in a private environment before continuing.")
    return token


def _request(host, path, token, body=None, mime=None, replay=None):
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = mime
    if replay:
        headers["Idempotency-Key"] = replay
    with closing(HTTPSConnection(host, timeout=45)) as session:
        session.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = session.getresponse()
        # Never follow a redirect with credentials or display provider errors.
        if response.status not in (200, 201):
            raise CheckError(f"{host} HTTP {response.status}. Check access and current records before retrying.")
        raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise CheckError("Response too large. Use a smaller batch.")
        return json.loads(raw)


def _bank(raw, key, token=None):
    boundary = secrets.token_hex(32)
    body = bytearray()
    if token:
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="token"\r\n\r\n{token}\r\n'.encode())
    body.extend((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="statement.xml"'
                 '\r\nContent-Type: application/xml\r\n\r\n').encode())
    body.extend(raw)
    body.extend(f"\r\n--{boundary}--\r\n".encode())
    operation = "confirm" if token else "preview"
    return _request(JOJU, "/api/v1/bank-imports/" + operation, key, body,
                    "multipart/form-data; boundary=" + boundary)


def check_file(path, key, *, confirm=False, seen=None):
    if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".xml":
        raise CheckError("Choose a regular .xml file.")
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if not 0 < len(raw) <= MAX_BYTES:
        raise CheckError("Statement is empty or exceeds 5 MiB.")
    digest = sha256(raw).hexdigest()
    if seen is not None and digest in seen:
        return
    result = _bank(raw, key)
    if seen is not None:
        seen.add(digest)
    rows = result["rows"]
    selected = sum(row["selected"] for row in rows)
    print(json.dumps({"file": path.name, "hash": digest[:12], "account": result["account"],
                      "selected": selected, "total":len(rows), "skipped":result["skipped"]}))
    for row in rows:
        fields = ("index", "date", "currency", "amount", "number", "status", "applied", "selected")
        if confirm:
            fields += ("customer", "payer", "balance", "remaining", "reference")
        print(json.dumps({k:row[k] for k in fields}))
    if not confirm or not selected:
        return
    if not sys.stdin.isatty():
        raise CheckError("Open an interactive terminal to confirm bank entries.")
    prompt = f"POST {selected} {digest[:12]}"
    if input(f"Check every selected payment and reversal. Type {prompt} to record them in Joju: ") != prompt:
        print("Cancelled.")
        return
    if not result.get("token"):
        raise CheckError("Missing review token. Preview again.")
    receipt = _bank(raw, key, result["token"])
    print(json.dumps({"bank_import": receipt["id"], "applied":receipt["applied_count"]}))


def watch(folder, key):
    if folder.is_symlink() or not folder.is_dir():
        raise CheckError("Choose a dedicated CAMT folder.")
    seen, previous = set(), {}
    while True:
        current = {}
        for item in sorted(folder.iterdir()):
            if item.suffix.lower() != ".xml" or item.is_symlink() or not item.is_file():
                continue
            stat = item.stat()
            current[item] = (stat.st_size, stat.st_mtime_ns)
            # Do not upload while the bank program is still writing a file.
            if previous.get(item) == current[item]:
                try:
                    check_file(item, key, seen=seen)
                except CheckError as exc:
                    print(json.dumps({"file":item.name, "error":str(exc)}), file=sys.stderr)
        previous = current
        time.sleep(60)


def _invoices(key):
    query = {"status":"outstanding", "filing":"all", "limit":100}
    index = defaultdict(list)
    while True:
        data = _request(JOJU, "/api/v1/assistant/records/invoices?" + urlencode(query), key)
        for doc in data["items"]:
            for meta, field in (("joju_invoice_id", "id"), ("joju_invoice_number", "number"),
                                ("joju_order_id", "reference")):
                if doc.get(field):
                    index[(meta, str(doc[field]))].append(doc)
        if data["next"] is None:
            return index
        if type(data["next"]) is not int or data["next"] <= query.get("after", 0):
            raise CheckError("Joju returned an invalid page.")
        query["after"] = data["next"]


def _intents(key, days):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    query = {"created[gte]": int(since.timestamp()), "limit":100, "expand[]":"data.latest_charge"}
    while True:
        batch = _request(STRIPE, "/v1/payment_intents?" + urlencode(query), key)
        yield from batch["data"]
        if not batch["has_more"]:
            return
        cursor = batch["data"][-1]["id"] if batch["data"] else ""
        if not re.fullmatch(r"pi_[A-Za-z0-9]+", cursor) or query.get("starting_after") == cursor:
            raise CheckError("Stripe returned an invalid page.")
        query["starting_after"] = cursor


def match(intent, index):
    """Only an exact, unambiguous, unreversed settlement may be proposed."""
    charge = intent.get("latest_charge")
    intent_id = intent["id"]
    if (not re.fullmatch(r"pi_[A-Za-z0-9]{1,100}", intent_id)
            or intent.get("status") != "succeeded" or not isinstance(charge, dict)
            or charge.get("payment_intent") != intent_id or charge.get("status") != "succeeded"
            or charge.get("paid") is not True or charge.get("captured") is not True
            or charge.get("disputed") is not False or charge.get("refunded") is not False
            or charge.get("amount_refunded") != 0):
        return "check_settlement", None
    currency = intent["currency"].upper()
    minor = intent["amount_received"]
    if (currency not in CODES or charge.get("currency") != intent["currency"]
            or type(minor) is not int or minor <= 0 or charge.get("amount_captured") != minor):
        return "check_amount", None
    matches = []
    meta = intent["metadata"]
    for field in ("joju_invoice_id", "joju_invoice_number", "joju_order_id"):
        if field not in meta:
            continue
        found = index.get((field, meta[field]), [])
        if len(found) != 1:
            return "unknown_or_ambiguous", None
        matches.append(found[0])
    if not matches or len({row["id"] for row in matches}) != 1:
        return "check_metadata", None
    doc = matches[0]
    amount = Decimal(minor).scaleb(-2)
    if doc["state"] != "issued" or doc["filing"] != "active" or currency != doc["currency"]:
        return "check_invoice", None
    if amount != Decimal(doc["totals"]["balance"]):
        return "balance_mismatch", None
    day = datetime.fromtimestamp(charge["created"], ZoneInfo("Europe/Zurich")).date()
    if day.isoformat() < doc["issue_date"]:
        return "before_issue", None
    method = "TWINT via Stripe" if charge["payment_method_details"]["type"] == "twint" else "Stripe"
    return "matched", {"action":"payment", "data":{
        "id":doc["id"], "version":doc["version"], "amount":format(amount, ".2f"), "currency":currency,
        "method":method, "date":day.isoformat(), "reference":intent_id,
    }}


def stripe(days, submit):
    token = _secret("STRIPE_READ_KEY")
    key = _secret("JOJU_ASSISTANT_KEY")
    if not token.startswith(("rk_test_", "rk_live_")):
        raise CheckError("Use a restricted Stripe read key.")
    if submit and not token.startswith("rk_live_"):
        raise CheckError("Test payments can only be previewed.")
    index = _invoices(key)
    visited = set()
    for intent in _intents(token, days):
        status, body = match(intent, index)
        output = {"intent":intent["id"], "status":status}
        if body:
            payment = body["data"]
            output.update(invoice=payment["id"], currency=payment["currency"], amount=payment["amount"],
                          method=payment["method"], date=payment["date"])
            if submit:
                if intent.get("livemode") is not True or intent["latest_charge"].get("livemode") is not True:
                    raise CheckError("Test payments can only be previewed.")
                if payment["id"] in visited:
                    output["status"] = "already_proposed_this_run"
                else:
                    result = _request(JOJU, "/api/v1/assistant/requests", key, json.dumps(body).encode(),
                                      "application/json", "stripe-" + intent["id"])
                    output.update(request=result["id"], status=result["state"])
                    visited.add(payment["id"])
        print(json.dumps(output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="source", required=True)
    camt = commands.add_parser("camt")
    camt.add_argument("path", type=Path)
    mode = camt.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="Preview stable XML in a dedicated folder")
    mode.add_argument("--confirm", action="store_true", help="Interactive confirmation for one file")
    processor = commands.add_parser("stripe")
    processor.add_argument("--days", type=int, default=7, help="Look back 1–90 days by PaymentIntent creation date")
    processor.add_argument("--submit", action="store_true", help="Queue live payment proposals for owner review")
    args = parser.parse_args()
    if args.source == "stripe":
        if not 1 <= args.days <= 90:
            parser.error("--days must be 1–90")
        stripe(args.days, args.submit)
    elif args.watch:
        watch(args.path, _secret("JOJU_BANK_KEY"))
    else:
        check_file(args.path, _secret("JOJU_BANK_KEY"), confirm=args.confirm)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Stopped.")
    except CheckError as error:
        sys.exit(str(error))
    except (OSError, HTTPException, InvalidOperation, KeyError, ValueError, TypeError, EOFError, OverflowError):
        sys.exit("Could not complete the check. Verify the connection, timezone data and latest records.")
