"""Shared language, date and number conventions for pages, documents and reports."""
import json
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from babel.core import Locale, get_global
from babel.numbers import format_decimal as babel_decimal, get_territory_currencies
from flask import request

from .finance import PRECISIONS
from .public_urls import DEFAULT_LANGUAGE, PUBLIC_PAGES

LANGUAGES = {"en": "English", "de": "Deutsch", "fr": "Français", "it": "Italiano"}
LOCALES = {"en": "en_GB", "de": "de_CH", "fr": "fr_CH", "it": "it_CH"}
# Keep the ISO countries and Kosovo, excluding CLDR special regions and unknown.
COUNTRY_CODES = frozenset(get_global("territory_languages")).difference(
    {"AC", "CP", "CQ", "DG", "EA", "IC", "TA", "ZZ"}
)
DATE_FORMATS = {
    "dd.mm.yyyy": "DD.MM.YYYY", "dd/mm/yyyy": "DD/MM/YYYY",
    "mm/dd/yyyy": "MM/DD/YYYY", "yyyy-mm-dd": "YYYY-MM-DD",
}
DEFAULT_DATE_FORMAT = "dd.mm.yyyy"
LABELS = json.loads(Path(__file__).with_name("translations.json").read_text(encoding="utf-8"))
BUSINESS_ZONE = ZoneInfo("Europe/Zurich")


@lru_cache(maxsize=len(LANGUAGES))
def country_options(language):
    names = Locale.parse(LOCALES[language]).territories

    def sort_key(code):
        name = unicodedata.normalize("NFD", names[code].casefold())
        return code != "CH", "".join(c for c in name if not unicodedata.combining(c))

    return tuple((code, names[code]) for code in sorted(COUNTRY_CODES, key=sort_key))


def country_currency(code):
    """Suggest a supported currency at setup. Users may override it later."""
    currencies = get_territory_currencies(code) if code in COUNTRY_CODES else ()
    return next((currency for currency in currencies if currency in PRECISIONS), "EUR")


def business_today():
    """Use the same calendar day for billing and reports even on UTC hosts."""
    return datetime.now(BUSINESS_ZONE).date()


def request_language():
    # Permanent homepage URLs take precedence over browser preferences and old query links.
    if request.endpoint == "pages.home" and (request.view_args or {}).get("home_lang"):
        return request.view_args["home_lang"]
    lang = request.args.get("lang")
    if lang in LANGUAGES:
        return lang
    # Honor the preference order even if a lower-ranked tag is an exact match.
    for tag, priority in request.accept_languages:
        base = tag.lower().replace("_", "-").split("-", 1)[0]
        if priority > 0 and base in LANGUAGES:
            return base
    if request.endpoint in PUBLIC_PAGES or request.blueprint == "discovery":
        return DEFAULT_LANGUAGE
    return "en"


def translate(language, en, de=None, fr=None, it=None):
    if language == "en":
        return en
    explicit = {"de": de, "fr": fr, "it": it}.get(language)
    if explicit is not None:
        return explicit
    return LABELS.get(language, {}).get(en, en)


def document_title(kind, language):
    if kind == "quote":
        return translate(language, "Quote", "Angebot", "Devis", "Preventivo")
    return translate(language, "Invoice", "Rechnung", "Facture", "Fattura")


def format_date(value, pattern=DEFAULT_DATE_FORMAT):
    """Render a calendar day without a time-zone offset or arbitrary format strings."""
    if not value:
        return "—"
    if isinstance(value, str):
        value = date.fromisoformat(value)
    if pattern not in DATE_FORMATS:
        pattern = DEFAULT_DATE_FORMAT
    return pattern.replace("yyyy", f"{value.year:04}").replace("mm", f"{value.month:02}").replace("dd", f"{value.day:02}")


def format_decimal(value, currency, language):
    digits = PRECISIONS[currency]
    pattern = "#,##0" + ("." + "0" * digits if digits else "")
    return babel_decimal(Decimal(value), pattern, locale=LOCALES[language])
