"""Public operator details and retention of records from earlier installations."""

from datetime import timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from flask import current_app, render_template

from .extensions import db
from .i18n import country_options, request_language
from .models import utcnow
from .public_urls import public_origin
from .validation import email, text

REQUEST_TTL = timedelta(days=30)


class PublicOperator(db.Model):
    __tablename__ = "public_operator"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    address = db.Column(db.String(400), nullable=False)
    contact = db.Column(db.String(254), nullable=False)


class ContactRequest(db.Model):
    """Legacy records remain exportable and expire on the original schedule."""

    __tablename__ = "contact_requests"

    id = db.Column(db.String(32), primary_key=True, default=lambda: uuid4().hex)
    created_at = db.Column(db.DateTime(timezone=True), index=True, default=utcnow, nullable=False)
    email = db.Column(db.String(254), nullable=False)
    topic = db.Column(db.String(16), nullable=False)
    language = db.Column(db.String(2), nullable=False)


def purge_contacts():
    ContactRequest.query.filter(ContactRequest.created_at <= utcnow() - REQUEST_TTL).delete(
        synchronize_session=False
    )


def configured_operator():
    """An invalid deployment profile must never reveal a previous DB profile."""
    config = current_app.config
    return any(
        config[key] for key in ("OPERATOR_NAME", "OPERATOR_ADDRESS", "OPERATOR_CONTACT")
    )


def _reply_address(value):
    if not value:
        return ""
    address = email(value)
    local = address.split("@")[0].split("+")[0].lower()
    if "".join(c for c in local if c.isalnum()) in {"noreply", "donotreply"}:
        raise ValueError("Use a monitored public email address.")
    return address


def operator_details():
    config = current_app.config
    site = (config["OPERATOR_WEBSITE"] or public_origin()).strip().rstrip("/")
    country = config["OPERATOR_COUNTRY"].strip().upper()
    try:
        origin = urlsplit(site)
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.path or origin.query or origin.fragment or "." not in origin.hostname
                or site != public_origin() or country not in dict(country_options("de"))):
            return None
        if configured_operator():
            name, address, contact = (config[key] for key in
                                      ("OPERATOR_NAME", "OPERATOR_ADDRESS", "OPERATOR_CONTACT"))
        else:
            saved = db.session.get(PublicOperator, 1)
            if not saved:
                return None
            name, address, contact = saved.name, saved.address, saved.contact
        return dict(name=text(name, "name", required=True, maximum=160),
                    address=text(address, "address", required=True, maximum=400),
                    contact=_reply_address(contact), country=country, website=site)
    except ValueError:
        return None


def legal_page(page):
    from .agreements import DPA, TERMS, PRIVACY
    from .legal_text import DOCUMENTS

    operator = operator_details()
    if operator:
        operator["country"] = dict(country_options(request_language()))[operator["country"]]
    title, *sections = DOCUMENTS[page]
    return render_template("privacy.html", page=page, heading=title, sections=sections,
                           edition={"dpa": DPA, "privacy": PRIVACY}.get(page, TERMS),
                           operator=operator, processing=current_app.config["OPERATOR_PROCESSING"])


def privacy():
    return legal_page("privacy")
