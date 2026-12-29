"""Render employee copies from the statement snapshot in its own language."""
from calendar import monthrange
from decimal import Decimal
from functools import partial

from babel.dates import format_date
from babel.numbers import format_decimal as local_number

from .i18n import LOCALES, format_decimal, translate
from .rendering import _image, _template, print_fonts
from .salary import LABELS
from .services import logo_bytes


def title(language):
    return translate(language, "Payslip", "Lohnabrechnung", "Fiche de salaire", "Conteggio salariale")


def _address(value):
    lines = [" ".join(line.split()) for line in value.splitlines() if line.strip()]
    return "\n".join(lines) if len(lines) <= 4 else ", ".join(lines)


def render_slip(row, *, draft=False):
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    company, person, pay = (row.snapshot[k] for k in ("company", "employee", "pay"))
    lang = person["language"]
    locale = LOCALES[lang]
    tr = partial(translate, lang)
    end = row.period_end
    period = format_date(end, "MMMM yyyy", locale=locale)
    if "start" in pay and (pay["start"] != end.replace(day=1).isoformat()
                           or end.day != monthrange(end.year, end.month)[1]):
        period = " – ".join(".".join(pay[key].split("-")[::-1]) for key in ("start", "end"))
    try:
        logo = _image(logo_bytes(company.get("logo")))
    except ValueError:
        logo = ""
    markup = _template(
        "documents/payslip.html", fonts=print_fonts(), title=title(lang), lang=lang, tr=tr,
        period=period, pay=pay, logo=logo, company=company, person=person, draft=draft,
        revision=getattr(row, "revision", None), voided=bool(getattr(row, "voided_at", None)),
        description=lambda line: line["label"] if line["code"] == "custom" else tr(*LABELS[line["code"]]),
        address=_address,
        amount=lambda value: format_decimal(value, "CHF", lang),
        rate=lambda value: local_number(Decimal(value), "#0.00#", locale=locale),
        hours=lambda value: local_number(Decimal(value), "#0.##", locale=locale),
    )
    fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False, fail_on_errors=True)
    return HTML(string=markup, url_fetcher=fetcher).write_pdf()
