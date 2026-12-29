"""Whitelist incoming fields before storing snapshots or rendering HTML."""

import re
from datetime import date
from decimal import Decimal

from email_validator import EmailNotValidError, validate_email

from .finance import PRECISIONS, decimal, number, percent
from .i18n import COUNTRY_CODES, DATE_FORMATS, DEFAULT_DATE_FORMAT, LANGUAGES

BRANDING = {
    "template": "modern", "accent": "#3159dc", "font": "Inter", "font_size": 10,
    "paper": "A4", "footer": "", "show_payment": True, "show_description": True,
    "swiss_qr": False, "logo_width": 11, "logo_position": "left",
    "show_tax": True, "show_unit": True, "show_email": True,
}
SWISS_STYLE = {**BRANDING, "template": "swiss", "accent": "#086353"}
PROFILE = {
    "name": "", "address": "", "postal_code": "", "city": "", "country": "CH",
    "email": "", "phone": "", "website": "", "registration": "", "tax_id": "",
    "iban": "", "bic": "", "bank": "", "logo": "", "currency": "CHF",
    "terms": 30, "prefix": "", "quote_prefix": "", "language": "en", "date_format": DEFAULT_DATE_FORMAT, "notes": "",
    "payment_instructions": "", "conditions": "",
}
# Quote defaults live in the profile JSON, outside the sender snapshot stored
# on each document. Invoice notes should never be printed on a new quote.
QUOTE_DEFAULTS = {"quote_terms": 30, "quote_notes": "", "quote_conditions": ""}
CUSTOMER = {
    "name": "", "contact": "", "email": "", "phone": "", "address": "",
    "postal_code": "", "city": "", "country": "CH", "tax_id": "", "terms": 30,
    "currency": "CHF",
}
PRODUCT = {"name": "", "unit": "", "price": "0", "tax": "0", "taxes": [], "description": ""}
ITEM = {**PRODUCT, "quantity": "1", "discount": "0", "product_id": None}
OPTIONS = {
    "title": "Invoice", "terms": 30, "language": "en", "date_format": DEFAULT_DATE_FORMAT, "reference": "",
    "tax_inclusive": False, "discount_type": "percent", "notes": "",
    "payment_instructions": "", "conditions": "", "signature": "",
}
LENGTHS = {
    "address": 500, "phone": 60, "city": 140, "tax_id": 100, "postal_code": 24,
    "notes": 10000, "conditions": 10000, "quote_notes": 10000, "quote_conditions": 10000,
    "payment_instructions": 5000,
    "footer": 500, "website": 300, "reference": 240, "unit": 40, "description": 20000,
}


def object_data(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object.")
    return data


def text(value, key, *, required=False, maximum=None):
    label = key.replace("_", " ").capitalize()
    if value is None:
        value = ""
    if not isinstance(value, str) or "\x00" in value or re.search(r"[\ud800-\udfff]", value):
        raise ValueError(f"{label} must be text.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{label} is required.")
    length = maximum or LENGTHS.get(key, 160)
    if len(value) > length:
        raise ValueError(f"{label} cannot exceed {length} characters.")
    return value


def integer(value, key, minimum=0, maximum=2147483647):
    if not re.fullmatch(r"[0-9]{1,10}", str(value)) or not minimum <= int(value) <= maximum:
        raise ValueError(f"{key.capitalize()} must be between {minimum} and {maximum}.")
    return int(value)


def choice(value, choices, key):
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"Invalid {key}.")
    return value


def business_country(value):
    return choice(text(value, "country", maximum=2).upper(), COUNTRY_CODES, "country")


def email(value):
    value = text(value, "email", required=True, maximum=254)
    try:
        return validate_email(value, check_deliverability=False, test_environment=True).normalized
    except EmailNotValidError as exc:
        raise ValueError("Please enter a valid email address.") from exc


def iso_date(value, key):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Enter a valid {key} date.") from exc


def combined_rate(taxes):
    return sum((Decimal(entry["rate"]) for entry in taxes), Decimal(0))


def named_taxes(value):
    """Store names and rates on each line so later settings edits cannot change a sale."""
    if not isinstance(value, list) or len(value) > 10:
        raise ValueError("Choose up to 10 taxes per item.")
    taxes = []
    seen = set()
    for entry in value:
        if set(object_data(entry)) != {"name", "rate"} or entry["rate"] in (None, ""):
            raise ValueError("Provide a name and a percentage for each tax.")
        name = text(entry["name"], "tax name", required=True, maximum=100)
        if not name.isprintable():
            raise ValueError("Use a single line for the tax name.")
        rate = number(percent(entry["rate"]))
        key = (name.casefold(), rate)
        if key in seen:
            raise ValueError("Select each tax only once.")
        seen.add(key)
        taxes.append({"name": name, "rate": rate})
    if combined_rate(taxes) > 100:
        raise ValueError("The combined tax rate cannot exceed 100%.")
    return taxes


def fields(data, defaults, *, required=False):
    data = object_data(data)
    result = {}
    for key, default in defaults.items():
        value = data.get(key, default)
        if key == "currency":
            value = choice(value, PRECISIONS, key)
        elif key == "language":
            value = choice(value, LANGUAGES, key)
        elif key == "date_format":
            value = choice(value, DATE_FORMATS, "date format")
        elif key == "country":
            value = text(value, key, maximum=2).upper()
            if value and not re.fullmatch(r"[A-Z]{2}", value):
                raise ValueError("Use a two-letter country code.")
        elif key in {"terms", "quote_terms"}:
            value = integer(value, key, maximum=3650)
        elif key in {"prefix", "quote_prefix"}:
            if not isinstance(value, str) or not re.fullmatch(r"[\w-]{0,24}", value):
                raise ValueError("Use 1 to 24 letters, digits, hyphens or underscores for prefix.")
        elif key == "email":
            value = email(value) if required and value else text(value, key, maximum=254)
        elif key == "price" or key == "quantity":
            value = number(decimal(value, label=key.capitalize()))
        elif key == "product_id":
            value = integer(value, key, minimum=1) if value else None
        elif key == "tax" or key == "discount":
            value = number(percent(value))
        elif key == "taxes":
            value = named_taxes(value)
        elif key == "discount_type":
            value = choice(value, ("fixed", "percent"), key)
        elif key == "template":
            value = choice(value, ("modern", "classic", "swiss"), key)
        elif key == "logo_width":
            value = integer(value, "logo width", 10, 55)
        elif key == "logo_position":
            value = choice(value, ("left", "above", "right"), "logo position")
        elif key == "font":
            value = choice(value, ("Inter", "serif"), key)
        elif key == "font_size":
            value = integer(value, "font size", 8, 14)
        elif key == "paper":
            value = choice(value, ("A4", "Letter"), key)
        elif key == "accent":
            if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise ValueError("Use a six-digit hex accent color.")
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(f"Invalid {key}.")
        else:
            value = text(value, key, required=required and key == "name")
        result[key] = value
    if result.get("taxes"):
        result["tax"] = number(combined_rate(result["taxes"]))
    return result
