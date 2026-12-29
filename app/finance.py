"""Decimal-only financial rules shared by the editor, saved invoices and PDFs."""

import re
from collections import defaultdict
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext


PRECISIONS = {
    "CHF": 2, "EUR": 2, "USD": 2, "GBP": 2, "CAD": 2, "CZK": 2,
    "DKK": 2, "HUF": 2, "ISK": 0, "JPY": 0, "KWD": 3, "NOK": 2,
    "PLN": 2, "RON": 2, "SEK": 2,
}
ZERO = Decimal(0)
HUNDRED = Decimal(100)


def number(value):
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def decimal(value, *, scale=4, maximum="999999999.9999", label="Number"):
    """Reject exponent, nonfinite, negative and excessive precision inputs."""
    if value is None or value == "":
        return ZERO
    if isinstance(value, float | bool) or not re.fullmatch(r"(?:[0-9]{1,18}(?:\.[0-9]{0,12})?|\.[0-9]{1,12})", str(value)):
        raise ValueError(f"{label} must be a nonnegative decimal string.")
    value = Decimal(value)
    if value > Decimal(maximum) or value != value.quantize(Decimal(1).scaleb(-scale)):
        raise ValueError(f"{label} must be at most {maximum} with up to {scale} decimal places.")
    return value


def percent(value):
    return decimal(value, maximum="100", scale=3, label="Percentage")


def money(value, currency):
    return decimal(value, scale=PRECISIONS[currency], maximum="999999999999999.999", label="Amount")


def calculate(data, paid=ZERO):
    """Round each line once and allocate discounts by its set of taxes.

    Spread an invoice discount pro rata using rounded cumulative allocations.
    Adjacent differences always sum to the discount, including penny residuals.
    Shipping is entered as a final charge, outside the taxable item subtotal.
    """
    with localcontext() as context:
        context.prec = 50
        return _calculate(data, paid)


def _included_taxes(parts, gross, minor, amounts, carries):
    """Split the included tax without changing the gross price by a cent.

    Each rate applies to the same net base. Allocate spare minor units to the
    largest remainders, carrying rounding differences for taxes shared across
    combinations. The canonical part order breaks ties.
    """
    rate = sum(part[0] for part in parts)
    denominator = HUNDRED + rate
    remaining = (gross * rate / denominator).quantize(minor, rounding=ROUND_HALF_UP)
    candidates = []
    for part in parts:
        exact = gross * part[0] / denominator
        share = exact.quantize(minor, rounding=ROUND_DOWN)
        amounts[part] += share
        remaining -= share
        if exact != share:
            carries[part] += exact - share
            candidates.append(part)
    candidates.sort(key=carries.get, reverse=True)
    for part in candidates[:int(remaining / minor)]:
        amounts[part] += minor
        carries[part] -= minor


def credit_shares(data):
    """Recover each position's gross and tax shares from the frozen invoice.

    Use the invoice calculator's exact discount allocations and tax carries.
    Rounding each row's tax independently would leak cents after partial returns.
    """
    with localcontext() as context:
        context.prec = 50
        shares = {}
        result = _calculate(data, ZERO, shares)
        if Decimal(result["shipping"]):
            shares[len(data["items"]) + 1] = (Decimal(result["shipping"]), {})
        return dict(sorted(shares.items()))


def split_taxes(gross, taxes, portion):
    """Cumulative allocation in minor units. Every component is monotone.

    Split the first tax from the whole, then the next from the remainder.
    Even a one-cent credit can never produce negative net or negative tax.
    The last portion always consumes the exact residual.
    """
    pieces = {}
    with localcontext() as context:
        context.prec = 50
        for key, tax in taxes.items():
            share = (tax * portion / gross).quantize(tax, rounding=ROUND_HALF_UP) if gross else ZERO
            pieces[key] = share
            portion -= share
            gross -= tax
    return pieces


def _calculate(data, paid, shares=None):
    currency = data.get("currency", "CHF")
    if not isinstance(currency, str) or currency not in PRECISIONS:
        raise ValueError("Unsupported currency.")
    minor = Decimal(1).scaleb(-PRECISIONS[currency])

    def rounded(value):
        return value.quantize(minor, rounding=ROUND_HALF_UP)

    def output(value):
        return format(rounded(value), "f")

    groups = defaultdict(Decimal)
    positions = defaultdict(list)
    lines = []
    for item in data.get("items", []):
        quantity = decimal(item.get("quantity", "1"), label="Quantity")
        price = decimal(item.get("price"), label="Price")
        amount = rounded(quantity * price * (HUNDRED - percent(item.get("discount"))) / HUNDRED)
        if amount > Decimal("999999999999999.999"):
            raise ValueError("Item amount too large.")
        if item.get("taxes"):
            parts = tuple(sorted((percent(t["rate"]), t["name"]) for t in item["taxes"]))
        else:
            parts = ((percent(item.get("tax")), ""),)
        groups[parts] += amount
        lines.append(output(amount))
        if shares is not None:
            positions[parts].append((len(lines), amount))
    subtotal = sum(groups.values(), ZERO)
    if data.get("discount_type", "percent") == "percent":
        discount = rounded(subtotal * percent(data.get("discount")) / HUNDRED)
    else:
        discount = min(subtotal, money(data.get("discount"), currency))
    shipping = money(data.get("shipping"), currency)
    inclusive = data.get("tax_inclusive", False)
    cumulative = allocated = ZERO
    amounts = defaultdict(Decimal)
    carries = defaultdict(Decimal)
    for parts, amount in sorted(groups.items()):
        cumulative += amount
        target = rounded(discount * cumulative / subtotal) if subtotal else ZERO
        net = amount - (target - allocated)
        allocated = target
        if shares is not None:
            previous = {part: amounts[part] for part in parts}
        if inclusive:
            _included_taxes(parts, net, minor, amounts, carries)
        else:
            for part in parts:
                amounts[part] += net * part[0] / HUNDRED
        if shares is not None:
            group_taxes = {p: rounded(amounts[p] - previous[p]) for p in parts}
            running = covered = ZERO
            used = {part: ZERO for part in parts}
            for index, price in positions[parts]:
                running += price
                share = rounded(net * running / amount) if amount else ZERO
                if inclusive:
                    to_date = split_taxes(net, group_taxes, share)
                else:
                    to_date = {p: rounded(previous[p] + share * p[0] / HUNDRED) - rounded(previous[p])
                               for p in parts}
                taxes = {p: to_date[p] - used[p] for p in parts}
                gross = share - covered + (ZERO if inclusive else sum(taxes.values(), ZERO))
                shares[index] = (gross, taxes)
                covered, used = share, to_date

    taxes = []
    tax = ZERO
    for (rate, name), value in sorted(amounts.items()):
        group_tax = rounded(value)
        entry = {"rate": number(rate), "amount": output(group_tax)}
        if name:
            entry["name"] = name
        taxes.append(entry)
        tax += group_tax
    total = subtotal - discount + shipping + (ZERO if inclusive else tax)
    if total > Decimal("999999999999999.999"):
        raise ValueError("Invoice amount too large.")
    return {
        "lines": lines, "subtotal": output(subtotal), "discount": output(discount),
        "shipping": output(shipping), "taxes": taxes, "tax": output(tax),
        "total": output(total), "paid": output(paid), "balance": output(total - paid),
    }
