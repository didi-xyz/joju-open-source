"""Public operator details and a minimal return-contact queue, separate from workspaces."""

from urllib.parse import urlsplit
from datetime import timedelta
from uuid import uuid4

from flask import abort, current_app, flash, g, redirect, render_template, request, session, url_for

from .extensions import db, limiter
from .i18n import BUSINESS_ZONE, country_options, request_language
from .models import utc_timestamp, utcnow
from .public_urls import ORIGIN, public_origin
from .validation import email, text

REQUEST_TTL = timedelta(days=30)
TOPICS = {
    "contact": ("General question", "Allgemeine Frage", "Question générale", "Domanda generale"),
    "support": ("Using Joju", "Hilfe mit Joju", "Utilisation de Joju", "Uso di Joju"),
    "feedback": ("Bug or suggestion", "Fehler oder Idee", "Erreur ou suggestion", "Errore o suggerimento"),
    "hosting": ("Source code and self-hosting", "Quellcode und eigener Betrieb", "Code et auto-hébergement", "Codice e hosting autonomo"),
    "security": ("Security concern", "Sicherheitsproblem", "Problème de sécurité", "Problema di sicurezza"),
    "privacy": ("Privacy question", "Frage zum Datenschutz", "Confidentialité", "Domanda sulla privacy"),
    "access": ("Access or export my data", "Datenauskunft oder Export", "Accès ou export", "Accesso o esportazione"),
    "correct": ("Correct my data", "Daten berichtigen", "Rectification", "Rettifica"),
    "delete": ("Delete my data", "Daten löschen", "Suppression", "Cancellazione"),
}


class PublicOperator(db.Model):
    __tablename__ = "public_operator"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    address = db.Column(db.String(400), nullable=False)
    contact = db.Column(db.String(254), nullable=False)


class ContactRequest(db.Model):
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
    return config["PUBLIC_URL"] == ORIGIN or any(
        config[key] for key in ("OPERATOR_NAME", "OPERATOR_ADDRESS", "OPERATOR_CONTACT")
    )


def _reply_address(value):
    if not value:
        return ""
    address = email(value)
    local = address.split("@")[0].split("+")[0].lower()
    if "".join(c for c in local if c.isalnum()) in {"noreply", "donotreply"}:
        raise ValueError("Use a monitored address or leave the public email blank.")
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
                    address=text(address, "address", required=config["PUBLIC_URL"] != ORIGIN, maximum=400),
                    contact=_reply_address(contact), country=country, website=site)
    except ValueError:
        return None


def reply_enabled():
    return not current_app.config["PRODUCTION"] or bool((current_app.config.get("ADMIN_EMAIL") or "").strip())


def legal_page(page, **options):
    from .agreements import DPA, TERMS, PRIVACY
    from .legal_text import document

    operator = operator_details()
    if operator:
        operator["country"] = dict(country_options(request_language()))[operator["country"]]
    hosted = current_app.config["PUBLIC_URL"] == ORIGIN
    title, *sections = document(page, hosted)
    return render_template("privacy.html", page=page, heading=title, sections=sections,
                           edition={"dpa": DPA, "privacy": PRIVACY}.get(page, TERMS), topics=TOPICS,
                           operator=operator, hosted=hosted, reply_enabled=reply_enabled(),
                           processing=current_app.config["OPERATOR_PROCESSING"], **options)


def privacy():
    return legal_page("privacy", received=session.pop("contact_received", False))


@limiter.limit("3 per hour; 8 per day")
def contact():
    # Never look up the supplied address or trigger a message / change to any account.
    if not reply_enabled():
        abort(404)
    if session.get("demo_token"):
        abort(403)
    if request.mimetype != "application/x-www-form-urlencoded":
        abort(415)
    lang = request_language()
    topic = request.form.get("topic")
    try:
        address = email(request.form.get("email"))
        if topic not in TOPICS or len(address) > 254:
            raise ValueError
    except ValueError:
        return legal_page("privacy", invalid=True), 422
    purge_contacts()
    db.session.add(ContactRequest(email=address, topic=topic, language=lang))
    db.session.commit()
    session["contact_received"] = True
    return redirect(url_for("discovery.privacy", lang=lang, _anchor="contact"), 303)


def owner_inbox():
    operator = operator_details()
    pending = ContactRequest.query.filter(ContactRequest.created_at > utcnow() - REQUEST_TTL)
    return render_template(
        "admin/privacy.html", operator=operator, topics=TOPICS, pending=pending.count(),
        ready=bool(operator), managed=configured_operator(),
        entries=pending.order_by(ContactRequest.created_at, ContactRequest.id).limit(50),
        date_label=lambda when: utc_timestamp(when).astimezone(BUSINESS_ZONE).strftime("%d.%m.%Y %H:%M"),
    )


def close_contact():
    entry = db.session.get(ContactRequest, request.form.get("entry", ""))
    if not entry:
        abort(404)
    db.session.delete(entry)
    db.session.commit()
    flash("Contact request closed and removed.", "success")
    return redirect(url_for("admin.privacy"), 303)


@limiter.limit("6 per minute; 20 per hour")
def publish_operator():
    from .admin import _event, _valid_password

    if configured_operator():
        abort(403)
    if request.form.get("confirm") != "yes":
        abort(400)
    if not _valid_password(g.platform_owner, request.form.get("password", "")):
        _event("login_failed")
        db.session.commit()
        flash("The owner password was incorrect. No details changed.", "error")
        return redirect(url_for("admin.privacy"), 303)

    try:
        contact_email = _reply_address(request.form.get("contact", "").strip())
        name = text(request.form.get("name"), "name", required=True, maximum=160)
        address = text(request.form.get("address"), "address", required=True, maximum=400)
        if len(contact_email) > 254:
            raise ValueError("Please enter a shorter email address.")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin.privacy"), 303)

    db.session.merge(PublicOperator(id=1, name=name, address=address, contact=contact_email))
    _event("operator_published")
    db.session.commit()
    flash("Public contact details updated.", "success")
    return redirect(url_for("admin.privacy"), 303)
