"""Allow only the printable report fields into a fresh, unsaved invoice."""
from decimal import Decimal, ROUND_HALF_UP

from .finance import decimal, number
from .i18n import translate
from .validation import ITEM, integer, iso_date, text


def work_prefill(form, lang):
    rate = decimal(form.get("rate", "").strip().replace(",", "."), scale=2, maximum="99999.99")
    if not rate:
        raise ValueError("Enter an hourly rate.")
    columns = [form.getlist(key) for key in ("day", "activity", "start", "end", "pause")]
    if not 1 <= len(columns[0]) <= 31 or len({len(c) for c in columns}) != 1:
        raise ValueError("Enter 1 to 31 complete shifts.")
    total = 0
    lines = []
    shifts = []
    for day, activity, start, end, pause in zip(*columns, strict=True):
        date = iso_date(day, "work")
        first, last = _minutes(start), _minutes(end)
        if any(date == d and first < stop and last > begin for d, begin, stop in shifts):
            raise ValueError("Work intervals cannot overlap.")
        shifts.append((date, first, last))
        duration = last - first - integer(pause or "0", "break", maximum=1439)
        if duration <= 0:
            raise ValueError("Check shift times and breaks.")
        total += duration
        task = text(activity, "activity", maximum=100)
        lines.append(f"{date:%d.%m.%Y} · {duration // 60} h {duration % 60:02} min" + (f" · {task}" if task else ""))
    title = text(form.get("project"), "project", maximum=100) or translate(
        lang, "Work report", "Arbeitsrapport", "Rapport de travail", "Rapporto di lavoro")
    # Calculate once, without rounding each interval. A repeating decimal hour
    # cannot be represented exactly in an invoice quantity (four decimal places).
    amount = (total * rate / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount == 0:
        raise ValueError("The charge must be at least CHF 0.01.")
    if total % 3:
        billing = {"quantity": "1", "price": number(amount)}
        lines.insert(0, f"{total // 60} h {total % 60:02} min × CHF {rate:.2f}/h")
    else:
        billing = {"quantity": number(Decimal(total) / 60), "unit": "h", "price": number(rate)}
    return {
        "business": text(form.get("business"), "business", maximum=100),
        "customer": text(form.get("customer"), "customer", maximum=100),
        "item": {**ITEM, **billing, "name": title, "description": "\n".join(lines)},
    }


def _minutes(value):
    if len(value) != 5 or value[2] != ":":
        raise ValueError("Enter a time as HH:MM.")
    return 60 * integer(value[:2], "hour", maximum=23) + integer(value[3:], "minute", maximum=59)
