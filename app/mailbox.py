"""Company mailbox settings and document delivery controls."""
import smtplib
import ssl
from email.utils import parseaddr

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import company_smtp, delivery, sent_mail
from .access import audit, membership, org_id, require_module, require_write, scoped
from .api import bp as api, payload, version_check
from .automations import _guard, _settings
from .delivery import Delivery, FollowUp, Mailbox
from .extensions import db, limiter
from .i18n import BUSINESS_ZONE, format_date
from .mail_senders import MailSender, resolve_sender, sender_addresses
from .models import Invoice, utc_timestamp
from .services import as_utc
from .validation import email, integer, text

bp = Blueprint("mailbox", __name__)


def _can_use_mailbox():
    return bool(not g.get("public_demo") and current_user.email_verified_at
                and not current_user.email.endswith("@demo.joju.invalid"))


def _eligible():
    if not _can_use_mailbox():
        abort(403)


class _AlreadyConnected(ValueError):
    pass


def _verify(sender):
    secret = request.form.get("secret", "")
    if not secret.strip() or len(secret) > 512 or not secret.isascii() or not secret.isprintable():
        raise ValueError("Check the app password.")
    sender.credential = company_smtp.vault(org_id()).encrypt(secret.encode()).decode()
    with company_smtp.authenticated(sender):
        pass


def _box_form(box):
    action = request.form.get("action")
    if (integer(request.form.get("version"), "version") != (box.version if box else 0)
            or (box and request.form.get("current_address", box.address) != box.address)):
        abort(409, "Reload email settings before making changes.")
    if action == "disconnect" and box:
        if request.form.get("address", box.address) != box.address or scoped(MailSender).first():
            abort(409, "Choose another default mailbox before removing this one.")
        db.session.delete(box)
        scoped(FollowUp).update({FollowUp.next_date: None, FollowUp.claim: None})
        audit("mailbox_disconnected")
    elif action == "templates" and box:
        templates = {}
        for kind in ("invoice", "quote", "reminder"):
            subject = text(request.form.get(kind + "_subject"), "subject", maximum=240)
            body = text(request.form.get(kind + "_body"), "body", maximum=4000)
            delivery.validate_template(subject, body)
            templates[kind] = {"subject": subject, "body": body}
        box.templates = templates
        box.allow_staff = request.form.get("staff") == "on"
        audit("mailbox_templates")
    elif (action == "connect" and not box) or (action == "add" and box):
        address = email(request.form.get("address"))
        host = text(request.form.get("host"), "host", maximum=253, required=True).lower()
        system_sender = parseaddr(current_app.config.get("SMTP_FROM") or "")[1]
        if not address.isascii() or address.lower() == system_sender.lower():
            raise ValueError("Check the mailbox address.")
        if any(address.lower() == existing.lower() for existing in sender_addresses(box)):
            raise _AlreadyConnected
        model = MailSender if box else Mailbox
        sender = model(organization_id=org_id(), address=address, host=host,
                       port=integer(request.form.get("port"), "port", 465, 587))
        _verify(sender)
        db.session.add(sender)
        if box:
            box.version += 1
        audit("mailbox_added" if box else "mailbox_connected")
    elif action in {"sent_on", "sent_off"} and box:
        sender = resolve_sender(box, request.form.get("address", ""), lock=True)
        if request.form.get("host") != sender.host:
            abort(409)
        sender.sent_host = sender.sent_credential = None
        if action == "sent_on":
            host = text(request.form.get("sent_host"), "host", maximum=253, required=True).lower()
            secret = request.form.get("sent_secret", "")
            if secret:
                if len(secret) > 512 or not secret.isascii() or not secret.isprintable():
                    raise ValueError("Invalid IMAP password.")
                sender.sent_credential = company_smtp.vault(org_id()).encrypt(secret.encode()).decode()
            sender.sent_host = host
            sent_mail.verify(sender)
        audit("mailbox_" + action)
        box.version += 1
    elif action in {"renew", "default", "remove"} and box:
        sender = resolve_sender(box, request.form.get("address", ""), lock=True)
        if action == "renew":
            # Never authenticate against a form-supplied host when renewing.
            if request.form.get("host") != sender.host:
                abort(409, "The mailbox changed. Refresh the page.")
            _verify(sender)
            audit("mailbox_reauthenticated")
        elif sender is box:
            abort(409, "Choose a different mailbox.")
        elif action == "default":
            # Keep templates, staff permissions and reminder schedules on the parent.
            for field in ("address", "host", "port", "credential", "sent_host", "sent_credential"):
                previous = getattr(box, field)
                setattr(box, field, getattr(sender, field))
                setattr(sender, field, previous)
            audit("mailbox_default_changed")
        else:
            db.session.delete(sender)
            audit("mailbox_removed")
        # All connection changes invalidate stale forms and in-flight reviews.
        box.version += 1
    else:
        abort(409)
    db.session.commit()


@bp.route("/settings/email", methods=["GET", "POST"])
@login_required
@limiter.limit("6 per minute", methods=["POST"])
def settings():
    from .document_email import example_message

    require_write(owner=True)
    _eligible()
    error = None
    if request.method == "POST":
        if request.args.get("workspace") != str(org_id()):
            abort(409)
        _settings(lock=True)
        try:
            _box_form(scoped(Mailbox).with_for_update().one_or_none())
            return redirect(url_for("mailbox.settings", saved=1), code=303)
        except (OSError, ValueError) as exc:
            db.session.rollback()
            # Provider replies may include credentials or untrusted text.
            if request.form.get("action") == "templates":
                error = "templates"
            elif request.form.get("action") == "sent_on":
                error = "sent"
            elif isinstance(exc, _AlreadyConnected):
                error = "duplicate"
            elif isinstance(exc, smtplib.SMTPAuthenticationError):
                error = "login"
            elif isinstance(exc, (ssl.SSLError, smtplib.SMTPNotSupportedError)):
                error = "secure"
            elif isinstance(exc, OSError):
                error = "server"
            else:
                error = "settings"
    recent = scoped(Delivery).join(Invoice, Invoice.id == Delivery.invoice_id).filter(
        Invoice.organization_id == org_id(),
    ).with_entities(Delivery, Invoice.number, Invoice.kind).order_by(Delivery.id.desc()).limit(15)
    pending = scoped(FollowUp).join(Invoice, Invoice.id == FollowUp.invoice_id).filter(
        Invoice.organization_id == org_id(), FollowUp.next_date.is_not(None),
        Invoice.state == "issued", Invoice.filing == "active",
        Invoice.total - Invoice.credited + Invoice.reminder_fees > Invoice.paid + Invoice.fees_paid
    ).with_entities(FollowUp, Invoice.number, Invoice.customer).order_by(FollowUp.next_date, Invoice.id).limit(50)
    extras = scoped(MailSender).with_entities(MailSender.address, MailSender.host, MailSender.port, MailSender.sent_host)
    return render_template(
        "mailbox.html", box=scoped(Mailbox).first(), senders=extras.order_by(MailSender.address).all(),
        oid=org_id(), error=error, trusted_host=sent_mail.trusted_host,
        example_message=example_message,
        recent=recent.all(), pending=pending.all(), display_date=format_date,
        swiss_time=lambda stamp: utc_timestamp(stamp).astimezone(BUSINESS_ZONE),
    ), 422 if error else 200


def sharing_options():
    """Choose actions for the current workspace without loading mailbox credentials."""
    role = membership().role
    if role == "viewer" or not _can_use_mailbox():
        return {}
    box = scoped(Mailbox).with_entities(Mailbox.allow_staff).first()
    return dict(mail_connected=bool(box and (role == "owner" or box.allow_staff)),
                mail_setup=not box and role == "owner")


def detail(doc):
    if membership().role == "viewer" or g.get("public_demo"):
        return {}
    history = scoped(Delivery).filter_by(invoice_id=doc.id).order_by(Delivery.id.desc()).limit(10).all()
    return dict(**sharing_options(), email_history=history,
                swiss_time=lambda stamp: utc_timestamp(stamp).astimezone(BUSINESS_ZONE), display_date=format_date)


def _summary(d):
    owner = membership().role == "owner"
    hidden = set(d.bcc or []) if not owner else set()
    return dict(id=d.id, invoice_id=d.invoice_id, status=d.status, sender=d.sender,
                additional_to=d.additional_to or [], subject=d.subject, sent_copy=d.sent_copy,
                cc=d.cc or [], bcc=(d.bcc or []) if owner else [], dsn_requested=d.dsn_requested,
                failures={addr: code for addr, code in (d.failures or {}).items() if addr not in hidden},
                recipient=d.recipient, reminder_id=d.reminder_id, at=as_utc(d.sent_at or d.created_at))


@api.get("/email/senders")
def email_senders():
    require_write(owner=True)
    _eligible()
    addresses = sender_addresses(scoped(Mailbox).first())
    return jsonify(connected=bool(addresses), default_sender=addresses[0] if addresses else None, senders=addresses)


@api.get("/email/deliveries")
def email_deliveries():
    """A workspace-wide, cursor-paginated submission ledger for administrators."""
    require_write(owner=True)
    _eligible()
    args = request.args
    if set(args) - {"status", "invoice_id", "after_id", "limit", "workspace"}:
        raise ValueError("Unknown email history filter.")
    limit = integer(args.get("limit", 50), "limit", 1, 100)
    after = integer(args.get("after_id", 0), "after_id")
    query = scoped(Delivery).filter(Delivery.id > after)
    if "invoice_id" in args:
        query = query.filter_by(invoice_id=integer(args["invoice_id"], "invoice_id", 1))
    if "status" in args:
        if args["status"] not in {"accepted", "failed", "unknown", "partial", "bounced"}:
            raise ValueError("Invalid delivery status.")
        query = query.filter_by(status=args["status"])
    rows = query.order_by(Delivery.id).limit(limit + 1).all()
    return jsonify(items=[_summary(d) for d in rows[:limit]],
                   next_after_id=rows[limit - 1].id if len(rows) > limit else None)


@api.get("/invoices/<int:invoice_id>/email-text")
def email_text(invoice_id):
    """Local email drafts use the same wording, without creating a link or sending."""
    from .document_email import compose_document

    require_write()
    doc = scoped(Invoice).filter_by(id=invoice_id).first_or_404()
    require_module(doc.kind + "s")
    if doc.filing == "trash" or doc.state not in {"issued", "draft"}:
        abort(409)
    row = delivery.letter(doc, request.args.get("reminder_id"))
    return jsonify(version=doc.version, **compose_document(doc, row))


@api.post("/invoices/<int:invoice_id>/delivery/preview")
@limiter.limit("20 per minute")
def delivery_preview(invoice_id):
    _eligible()
    doc = scoped(Invoice).filter_by(id=invoice_id).first_or_404()
    return jsonify(delivery.preview(scoped(Mailbox).first(), doc, payload()))


@api.route("/invoices/<int:invoice_id>/delivery", methods=["GET", "POST"])
@limiter.limit("12 per minute", methods=["POST"])
def deliver(invoice_id):
    _eligible()
    if request.method == "POST":
        data = dict(payload())
        nonce = request.headers.get("Idempotency-Key") if g.get("integration_key_id") else data.pop("request_id", None)
        if not isinstance(nonce, str):
            raise ValueError("A request ID is required.")
        return jsonify(_summary(delivery.send(invoice_id, data, nonce)))
    doc = scoped(Invoice).filter_by(id=invoice_id).first_or_404()
    box = scoped(Mailbox).first()
    delivery.authorize(doc, box)
    row = delivery.letter(doc, request.args.get("reminder_id"))
    history = scoped(Delivery).filter_by(invoice_id=doc.id).order_by(Delivery.id.desc()).limit(50).all()
    return jsonify(sender=box.address, senders=sender_addresses(box), recipient=(doc.customer or {}).get("email") or "",
                   version=doc.version, link=row is None, last_delivery_id=history[0].id if history else 0,
                   **delivery.compose(box, doc, row), history=[_summary(d) for d in history])


@api.post("/invoices/<int:invoice_id>/followup")
def followup(invoice_id):
    require_write(owner=True)
    require_module("invoices")
    _eligible()
    data = payload()
    if set(data) - {"version", "days", "last_level"} or "days" not in data:
        raise ValueError("Set days to 0 to stop reminders.")
    if data["days"] == 0:
        _settings(lock=True)
    else:
        _guard()
    doc = scoped(Invoice).filter_by(id=invoice_id, kind="invoice").with_for_update().first_or_404()
    version_check(doc, data)
    days = integer(data["days"], "days", 0, 365)
    if days:
        delivery.authorize(doc, scoped(Mailbox).first())
    delivery.plan(doc, days, data.get("last_level", 1))
    db.session.commit()
    rule = scoped(FollowUp).filter_by(invoice_id=doc.id).first()
    return jsonify(next_date=rule.next_date.isoformat() if rule and rule.next_date else None)
