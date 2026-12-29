"""Public, request-scoped invoice creation. No account, catalog or draft lookup."""

from base64 import b64decode
from binascii import Error as Base64Error
from datetime import timedelta
from decimal import Decimal

from flask import Blueprint, jsonify, request

from .document_email import compose_document
from .extensions import limiter
from .finance import PRECISIONS, calculate, money, number, percent
from .i18n import DEFAULT_DATE_FORMAT, LANGUAGES, business_today, country_currency, document_title, translate
from .rendering import _document, _download, render_pdf
from .uploads import _image
from .validation import (
    BRANDING, CUSTOMER, ITEM, OPTIONS, PROFILE, SWISS_STYLE, choice, email, fields, iso_date, object_data, text,
)

bp = Blueprint("guest", __name__, url_prefix="/free")
MAX_LOGO = 2 * 1024 * 1024


def initial_document(lang, country="CH"):
    language = choice(lang, LANGUAGES, "language")
    currency = country_currency(country)
    today = business_today()
    data = {
        **OPTIONS, "kind": "invoice", "title": document_title("invoice", language),
        "number": "0001", "language": language, "date_format": DEFAULT_DATE_FORMAT,
        "business": {**PROFILE, "language": language, "country": country, "currency": currency},
        "customer": {**CUSTOMER, "country": country, "currency": currency},
        "branding": (SWISS_STYLE if country == "CH" else BRANDING).copy(),
        "currency": currency, "items": [ITEM.copy()],
        "issue_date": today.isoformat(), "due_date": (today + timedelta(days=OPTIONS["terms"])).isoformat(),
        "discount": "0", "shipping": "0", "status": "draft",
    }
    data["totals"] = calculate(data)
    return data


def _logo(value, lang):
    if value in (None, ""):
        return b""
    message = translate(
        lang, "Choose a PNG or JPEG logo up to 2 MB.",
        "Wählen Sie ein PNG- oder JPEG-Logo bis 2 MB.",
        "Choisissez un logo PNG ou JPEG de 2 Mo maximum.",
        "Scegli un logo PNG o JPEG fino a 2 MB.",
    )
    prefix, _, payload = value.partition(",") if isinstance(value, str) else ("", "", "")
    if prefix not in ("data:image/png;base64", "data:image/jpeg;base64") or len(payload) > 4 * ((MAX_LOGO + 2) // 3):
        raise ValueError(message)
    try:
        raw = b64decode(payload, validate=True)
        if not raw or len(raw) > MAX_LOGO:
            raise ValueError
        # Reuse the still-image decoder and metadata-stripping PNG encoder only.
        content = _image(raw)
        if len(content) > MAX_LOGO:
            raise ValueError
        return content
    except (Base64Error, ValueError) as exc:
        raise ValueError(message) from exc


def _no_references(record):
    object_data(record)
    for key in ("id", "organization_id", "customer_id", "invoice_id", "product_id", "logo_id", "attachment_id"):
        if record.get(key) is not None:
            raise ValueError("Free invoices cannot reference saved records.")
    return record


def _interface_language(fallback):
    preferred = request.headers.get("X-UI-Language")
    return preferred if preferred in LANGUAGES else fallback


def _read():
    raw = _no_references(request.get_json())
    if raw.get("attachments") or raw.get("payments") or raw.get("kind", "invoice") != "invoice":
        raise ValueError("Free invoices do not accept payments, attachments or other document types.")
    language = choice(raw.get("language", "en"), LANGUAGES, "language")
    business = _no_references(raw.get("business", {}))
    # Never pass a guest-supplied URL into the authenticated logo resolver.
    profile = fields({**business, "logo": ""}, PROFILE)
    data = initial_document(language, profile["country"])
    data.update(fields({**data, **raw}, OPTIONS))
    data["number"] = text(raw.get("number", data["number"]), "number", maximum=60)
    data["currency"] = currency = choice(raw.get("currency", data["currency"]), PRECISIONS, "currency")
    data["branding"] = fields(raw.get("branding", {}), data["branding"])
    data["business"] = profile
    if profile["country"] != "CH":
        data["branding"]["swiss_qr"] = False
    customer = raw.get("customer")
    if customer is not None:
        data["customer"] = fields(_no_references(customer), data["customer"])
    for key in ("issue_date", "due_date"):
        data[key] = iso_date(raw.get(key, data[key]), key.replace("_date", "")).isoformat()
    data["shipping"] = number(money(raw.get("shipping"), currency))
    discount = raw.get("discount")
    data["discount"] = number(percent(discount) if data["discount_type"] == "percent" else money(discount, currency))
    items = raw.get("items", data["items"])
    if not isinstance(items, list) or len(items) > 1000:
        raise ValueError("Provide up to 1,000 line items.")
    data["items"] = [fields(_no_references(row), ITEM) for row in items]
    if sum(len(row["description"]) for row in data["items"]) > 200_000:
        raise ValueError("Shorten item descriptions to 200,000 characters in total.")
    data["totals"] = calculate(data)
    return data, _logo(business.get("logo"), _interface_language(language))


def _require_complete(data):
    lang = _interface_language(data["language"])
    if not data["number"] or not data["business"]["name"] or not data["customer"]["name"]:
        raise ValueError(translate(
            lang, "Enter the invoice number, your business name and the customer's name.",
            "Geben Sie Rechnungsnummer, Firmenname und Kundenname ein.",
            "Indiquez le numéro de facture, votre entreprise et le nom du client.",
            "Inserisci il numero di fattura, il nome della tua azienda e del cliente.",
        ))
    if not data["items"] or any(not row["name"] or Decimal(row["quantity"]) <= 0 for row in data["items"]):
        raise ValueError(translate(
            lang, "Add at least one item. Each item needs a name and a positive quantity.",
            "Fügen Sie mindestens eine Position mit Bezeichnung und positiver Menge hinzu.",
            "Ajoutez au moins un article avec un nom et une quantité positive.",
            "Aggiungi almeno una voce con un nome e una quantità positiva.",
        ))
    if data["due_date"] < data["issue_date"]:
        raise ValueError(translate(
            lang, "Due date cannot precede the issue date.",
            "Die Fälligkeit darf nicht vor dem Rechnungsdatum liegen.",
            "La date d'échéance ne peut pas précéder la date de facturation.",
            "La scadenza non può precedere la data della fattura.",
        ))
    if data["discount_type"] == "fixed" and Decimal(data["discount"]) > Decimal(data["totals"]["subtotal"]):
        raise ValueError(translate(
            lang, "Discount exceeds the subtotal.", "Der Rabatt übersteigt die Zwischensumme.",
            "La remise dépasse le sous-total.", "Lo sconto supera il subtotale.",
        ))


@bp.errorhandler(ValueError)
def invalid_input(error):
    return jsonify(error=str(error)), 422


@bp.post("/preview")
@limiter.limit("360 per minute")
def preview():
    data, logo = _read()
    # A logo selected in the browser can stay on the device until PDF export.
    data["local_logo"] = not logo and request.get_json().get("local_logo") is True
    markup, warning = _document(data, preview=True, inline_logo=logo)
    return jsonify(html=markup, totals=data["totals"], warning=warning)


@bp.post("/pdf")
@limiter.shared_limit("12 per minute", scope="guest-render")
def pdf():
    data, logo = _read()
    _require_complete(data)
    return _download(render_pdf(data, inline_logo=logo), data["number"])


@bp.post("/email-draft")
@limiter.shared_limit("12 per minute", scope="guest-render")
def email_draft():
    from .lifecycle import message_file

    data, logo = _read()
    _require_complete(data)
    address = data["customer"].get("email")
    recipient = email(address) if address else None
    return message_file(
        number=data["number"], kind="invoice", recipient=recipient,
        pdf=render_pdf(data, inline_logo=logo), **compose_document(data),
    )
