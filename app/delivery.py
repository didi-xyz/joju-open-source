"""Customer email. Reserve once before handing a message to an external server."""
from dataclasses import dataclass
from datetime import timedelta
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from hashlib import sha256
import json
import re
import smtplib

from cryptography.fernet import InvalidToken
from flask import abort, current_app, g, request, session
from flask_login import current_user, login_user
from werkzeug.utils import secure_filename

from . import company_smtp, reminders
from .access import audit, membership, org_id, require_module, require_write, scoped
from .api import version_check
from .automations import _guard, _settings
from .document_email import TEMPLATE_FIELD, compose_document, message_text
from .extensions import db
from .i18n import business_today, translate
from .mail_senders import resolve_sender
from .models import Invoice, Membership, User, utcnow
from .services import invoice_attachments
from .validation import email, integer


class Mailbox(db.Model):
    __tablename__ = "company_mailboxes"
    organization_id = db.Column(db.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    address = db.Column(db.String(254), nullable=False)
    host = db.Column(db.String(253), nullable=False)
    port = db.Column(db.Integer, nullable=False)
    credential = db.Column(db.Text, nullable=False)
    sent_host = db.Column(db.String(253))
    sent_credential = db.Column(db.Text)
    templates = db.Column(db.JSON, nullable=False, default=dict)
    allow_staff = db.Column(db.Boolean, nullable=False, default=False)
    version = db.Column(db.Integer, nullable=False)
    __mapper_args__ = {"version_id_col": version}


class Delivery(db.Model):
    __tablename__ = "document_deliveries"
    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    invoice_id = db.Column(db.ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False)
    reminder_id = db.Column(db.ForeignKey("invoice_reminders.id", ondelete="CASCADE"))
    sender = db.Column(db.String(254), nullable=False)
    recipient = db.Column(db.String(254), nullable=False)
    additional_to = db.Column(db.JSON(none_as_null=True))
    subject = db.Column(db.String(240))
    sent_at = db.Column(db.DateTime(timezone=True))
    sent_copy = db.Column(db.String(16))
    cc = db.Column(db.JSON(none_as_null=True))
    bcc = db.Column(db.JSON(none_as_null=True))
    failures = db.Column(db.JSON(none_as_null=True))
    dsn_requested = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    status = db.Column(db.String(16), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    body_hash = db.Column(db.String(64), nullable=False)
    __table_args__ = (db.UniqueConstraint("organization_id", "request_hash"),
                      db.Index(None, "organization_id", "invoice_id"))

    @property
    def to_addresses(self):
        return [self.recipient, *(self.additional_to or [])]


class FollowUp(db.Model):
    __tablename__ = "invoice_followups"
    organization_id = db.Column(db.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    invoice_id = db.Column(db.ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True)
    owner_id = db.Column(db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    next_date = db.Column(db.Date, index=True)
    days = db.Column(db.Integer, nullable=False)
    last_level = db.Column(db.Integer, nullable=False)
    level = db.Column(db.Integer, nullable=False)
    claim = db.Column(db.String(64))


def authorize(doc, box):
    require_write()
    require_module(doc.kind + "s")
    if not box:
        abort(409, "Connect your company mailbox first.")
    if membership().role != "owner" and not box.allow_staff:
        abort(403)
    if doc.filing != "active" or doc.state != "issued":
        abort(409, "Choose an active, issued document.")


def letter(doc, reminder_id):
    if reminder_id is None:
        return None
    row = reminders.letters(doc).filter_by(id=integer(reminder_id, "reminder", 1)).first_or_404()
    reminders._require_current(doc, row)
    if doc.balance <= 0:
        abort(409)
    return row


_MAX_WIDTH = {"customer": 160, "company": 160, "number": 48, "title": 160, "due": 10, "total": 40, "balance": 40}


def validate_template(subject, body):
    """Reject misspelled placeholders before they reach a scheduled customer email."""
    if len(subject.splitlines()) > 1 or any(ord(c) < 32 or ord(c) == 127 for c in subject):
        raise ValueError("Use one line for the subject.")
    for value in (subject, body):
        remainder = TEMPLATE_FIELD.sub("", value)
        fields = TEMPLATE_FIELD.findall(value)
        if "{" in remainder or "}" in remainder or set(fields) - _MAX_WIDTH.keys():
            raise ValueError("Use only the listed placeholders.")
        if len(remainder) + sum(_MAX_WIDTH[field] for field in fields) > 6000:
            raise ValueError("Too many template fields.")


def compose(box, doc, row):
    kind = "reminder" if row else doc.kind
    return compose_document(doc, row, template=box.templates.get(kind))


@dataclass(frozen=True, repr=False)
class Outgoing:
    sender: str
    recipient: str
    subject: str
    body: str
    link: bool
    files: list[tuple[str, str, bytes]]
    additional_to: list[str]
    cc: list[str]
    bcc: list[str]

    def preview(self):
        return dict(sender=self.sender, recipient=self.recipient, subject=self.subject, body=self.body,
                    **{key: getattr(self, key) for key in COPY_FIELDS if getattr(self, key)},
                    link=self.link, attachments=[dict(name=name, content_type=mime, size=len(content))
                                                 for name, mime, content in self.files])


COPY_FIELDS = ("additional_to", "cc", "bcc")


def _validate_options(data, *, automatic=False):
    allowed = {"version", "reminder_id", "subject", "body", "link"}
    if not automatic:
        allowed.update({"sender", "recipient", *COPY_FIELDS, "last_delivery_id"})
        if "integration_key_id" not in g:
            allowed.add("expected_sender")
    if set(data) - allowed or type(data.get("link", True)) is not bool:
        raise ValueError("Invalid mail options.")
    for key in ("sender", "recipient"):
        if key in data and (not isinstance(data[key], str) or any(ord(c) < 32 for c in data[key])):
            raise ValueError("Enter a single email address.")
    if "last_delivery_id" in data and (type(data["last_delivery_id"]) is not int or data["last_delivery_id"] < 0):
        raise ValueError("Expected a non-negative last_delivery_id.")


def _review(box, doc, data, *, lock=False):
    """Use the same address, version and reminder checks in preview and submission."""
    version_check(doc, data)
    if data.get("expected_sender", box.address) != box.address:
        abort(409, translate(request.headers.get("X-UI-Language", "en"),
            "The sending account changed. Reopen the message.",
            "Das Absenderkonto hat sich geändert. Öffne die Nachricht erneut.",
            "Le compte d’envoi a changé. Rouvrez le message.",
            "L’account di invio è cambiato. Riapri il messaggio."))
    latest = scoped(Delivery).filter_by(invoice_id=doc.id).with_entities(Delivery.id).order_by(Delivery.id.desc()).first()
    last_id = latest.id if latest else 0
    if data.get("last_delivery_id", last_id) != last_id:
        abort(409, translate(request.headers.get("X-UI-Language", "en"),
            "Email history changed. Check it before sending again.",
            "Der E-Mail-Verlauf hat sich geändert. Prüfe ihn vor dem erneuten Versand.",
            "L’historique des envois a changé. Vérifiez-le avant de renvoyer le message.",
            "La cronologia degli invii è cambiata. Controllala prima di inviare di nuovo."))
    sender = resolve_sender(box, data.get("sender"), lock=lock)
    row = letter(doc, data.get("reminder_id"))
    return sender, row, last_id


def _copies(data, recipient):
    seen = {recipient.casefold()}
    copies = {}
    for name in COPY_FIELDS:
        values = data.get(name, [])
        if not isinstance(values, list) or len(seen) + len(values) > 11:
            raise ValueError("Use address arrays with up to 11 recipients in total.")
        copies[name] = []
        for value in values:
            if not isinstance(value, str) or any(ord(c) < 32 for c in value):
                raise ValueError("Enter one address per copy.")
            address = email(value)
            if address.casefold() in seen:
                raise ValueError("Enter each email address only once.")
            seen.add(address.casefold())
            copies[name].append(address)
    return copies


def _prepare(box, sender, doc, row, data):
    from .lifecycle import MAX_EMAIL_FILES
    from .rendering import render_invoice_pdf

    recipient = email(data.get("recipient", (doc.customer or {}).get("email")))
    copies = _copies(data, recipient)
    content = message_text(compose(box, doc, row), data)
    include_link = data.get("link", row is None)
    if include_link and row:
        raise ValueError("Reminders are sent as PDFs only.")
    if include_link and doc.kind == "quote" and any(copies.values()):
        raise ValueError("Send a quote approval link to one recipient only. Disable the link to add copies.")
    filename = secure_filename(doc.number) or doc.kind
    if row:
        filename += f"-reminder-{row.level}"
    pdf = reminders.pdf_bytes(doc, row) if row else render_invoice_pdf(doc)
    files = [(filename + ".pdf", "application/pdf", pdf)]
    if not row:
        files.extend((a.name, a.mime_type, a.content) for a in invoice_attachments(doc) if not a.append_to_pdf)
    if sum(len(blob) for _, _, blob in files) > MAX_EMAIL_FILES:
        raise ValueError("Email attachments exceed 17 MB.")
    return Outgoing(sender=sender.address, recipient=recipient, link=include_link, files=files, **copies, **content)


def preview(box, doc, data):
    """Render the files without allocating a public link, claiming a send or using SMTP."""
    authorize(doc, box)
    _validate_options(data)
    sender, row, last_id = _review(box, doc, data)
    prepared = _prepare(box, sender, doc, row, data)
    if prepared.link:
        from .quote_review import check_email_share
        check_email_share(doc)
    return dict(version=doc.version, last_delivery_id=last_id, **prepared.preview())


def _message(doc, prepared):
    from .lifecycle import email_share_url

    message = EmailMessage(policy=policy.SMTP)
    message["From"] = prepared.sender
    message["To"] = ", ".join([prepared.recipient, *prepared.additional_to])
    if prepared.cc:
        message["Cc"] = ", ".join(prepared.cc)
    # Blind copies exist only in the SMTP envelope, never in the message.
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = make_msgid(domain=prepared.sender.split("@")[1])
    message["Subject"] = prepared.subject
    body, link = prepared.body, None
    if prepared.link:
        link = (f"https://sandbox.invalid/shared/{doc.id}" if _sandbox()
                else email_share_url(doc, pdf=prepared.files[0][2]))
        label = translate(doc.options["language"], "View quote", "Angebot ansehen",
                          "Consulter le devis", "Visualizza preventivo") if doc.kind == "quote" else translate(
            doc.options["language"], "View invoice", "Rechnung ansehen", "Consulter la facture", "Visualizza fattura")
        body += f"\n\n{label}\n{link}"
    # Accented Swiss text must also work through servers without 8BITMIME.
    message.set_content(body, cte="quoted-printable")
    for name, mime, blob in prepared.files:
        main, sub = mime.split("/")
        message.add_attachment(blob, maintype=main, subtype=sub, filename=name)
    return message, link


def stop_followup(doc):
    """Disarm both upcoming reminders and any claim awaiting its final check."""
    stopped = scoped(FollowUp).filter_by(invoice_id=doc.id).filter(
        db.or_(FollowUp.next_date.is_not(None), FollowUp.claim.is_not(None))
    ).update({FollowUp.next_date: None, FollowUp.claim: None}, synchronize_session=False)
    if stopped:
        audit("followup_stopped", invoice=doc)


def plan(doc, days, last_level):
    require_write(owner=True)
    if doc.kind != "invoice":
        abort(409)
    if not days:
        stop_followup(doc)
        return
    rule = scoped(FollowUp).filter_by(invoice_id=doc.id).with_for_update().one_or_none()
    if doc.balance <= 0 or doc.reminder_count >= 3 or doc.delivery_status not in ("sent", "viewed"):
        abort(409, "Choose a sent, unpaid invoice.")
    email(doc.customer.get("email"))
    days = integer(days, "days", 1, 365)
    last_level = integer(last_level, "last level", doc.reminder_count + 1, 3)
    previous = reminders.letters(doc).filter_by(level=doc.reminder_count).first()
    if not rule:
        rule = FollowUp(organization_id=org_id(), invoice_id=doc.id)
        db.session.add(rule)
    rule.days, rule.owner_id, rule.claim = days, current_user.id, None
    rule.last_level, rule.level = last_level, doc.reminder_count + 1
    rule.next_date = max(business_today(), (previous or doc).due_date + timedelta(days=days))
    audit("followup_scheduled", invoice=doc, details={"date": rule.next_date.isoformat()})


def _sandbox():
    return bool(current_app.config.get("SANDBOX") or g.get("sandbox"))


def fingerprint_for(nonce, *, automatic=False):
    if not nonce or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", nonce):
        raise ValueError("Supply an Idempotency-Key of 8 to 128 characters.")
    source = "job" if automatic else f"key:{g.integration_key_id}" if "integration_key_id" in g else f"user:{current_user.id}"
    return sha256(f"{source}:{nonce}".encode()).hexdigest()


def replay(fingerprint, digest):
    previous = scoped(Delivery).filter_by(request_hash=fingerprint).first()
    if previous and previous.body_hash != digest:
        abort(409, "That request ID has already been used.")
    if previous:
        g.replayed = True
    return previous


def _submit(sender, prepared, message, dispatch):
    if _sandbox():
        from .api_sandbox import simulate_email

        sample = prepared.preview()
        sample.update(body=message.get_body().get_content(), cc=prepared.cc, bcc=prepared.bcc)
        result = simulate_email(**sample, invoice_id=dispatch.invoice_id, delivery_id=dispatch.id)
        return result if result in ("failed", "unknown") else "accepted"
    from .delivery_reports import envelope_id

    # A disconnect after DATA is ambiguous. Never automatically retry it.
    result = "failed"
    try:
        with company_smtp.authenticated(sender) as smtp:
            options = {}
            if smtp.has_extn("dsn"):
                dispatch.dsn_requested = True
                options = dict(mail_options=["RET=HDRS", "ENVID=" + envelope_id(dispatch)],
                               rcpt_options=["NOTIFY=FAILURE"])
            result = "unknown"
            recipients = [prepared.recipient, *prepared.additional_to, *prepared.cc, *prepared.bcc]
            refused = smtp.send_message(message, to_addrs=recipients, **options)
            if refused:
                # Some recipients already received the email. Never retry the entire set.
                dispatch.failures = {address: str(code) for address, (code, _) in refused.items()}
                result = "partial"
            else:
                result = "accepted"
    except smtplib.SMTPRecipientsRefused as exc:
        dispatch.failures = {address: str(code) for address, (code, _) in exc.recipients.items()}
        result = "failed"
    except (smtplib.SMTPResponseException, smtplib.SMTPNotSupportedError):
        result = "failed"
    except (OSError, InvalidToken, ValueError, UnicodeError):
        pass
    return result


def send(doc_id, data, nonce, *, automatic=False, combined_digest=None):
    _validate_options(data, automatic=automatic)
    fingerprint = fingerprint_for(nonce, automatic=automatic)
    digest = combined_digest or sha256(json.dumps([doc_id, data], sort_keys=True).encode()).hexdigest()
    guarded = automatic or "integration_key_id" in g
    if guarded:
        _guard()
    else:
        _settings(lock=True)
    box = scoped(Mailbox).with_for_update().one_or_none()
    doc = scoped(Invoice).filter_by(id=doc_id).with_for_update().first_or_404()
    authorize(doc, box)
    previous = replay(fingerprint, digest)
    if previous:
        return previous
    sender, row, _ = _review(box, doc, data, lock=True)
    prepared = _prepare(box, sender, doc, row, data)
    message, link = _message(doc, prepared)
    if automatic:
        rule = scoped(FollowUp).filter_by(invoice_id=doc_id).one()
        rule.claim = fingerprint
    dispatch = Delivery(organization_id=org_id(), invoice_id=doc.id, reminder_id=row.id if row else None,
                        sender=prepared.sender, recipient=prepared.recipient, status="unknown",
                        additional_to=prepared.additional_to or None, subject=prepared.subject,
                        cc=prepared.cc or None, bcc=prepared.bcc or None,
                        request_hash=fingerprint, body_hash=digest)
    db.session.add(dispatch)
    audit("email_requested", invoice=doc, details={"automatic": automatic})
    db.session.flush()
    version, box_version, credential, dispatch_id = doc.version, box.version, sender.credential, dispatch.id
    # Commit a durable claim. If a process dies during DATA, no worker or
    # idempotent retry can submit the same message a second time.
    db.session.commit()
    if "integration_key_id" in g and not _sandbox():
        from .integrations import authenticate_key
        authenticate_key(scope="workspace")
    if not User.query.filter(User.id == current_user.id, User.disabled_at.is_(None),
                             User.email_verified_at.is_not(None)).with_for_update(read=True).first():
        abort(403)
    require_write(owner=automatic)
    if guarded:
        _guard()
    else:
        _settings(lock=True)
    box = scoped(Mailbox).populate_existing().with_for_update().one_or_none()
    doc = scoped(Invoice).filter_by(id=doc_id).populate_existing().with_for_update().one()
    authorize(doc, box)
    dispatch = scoped(Delivery).filter_by(id=dispatch_id).with_for_update().one()
    result = "failed"
    if automatic:
        rule = scoped(FollowUp).filter_by(invoice_id=doc_id).populate_existing().with_for_update().one()
    if (doc.version == version and box.version == box_version
            and (not automatic or rule.claim == fingerprint)):
        try:
            sender = resolve_sender(box, dispatch.sender, lock=True)
        except ValueError:
            pass
        else:
            if sender.credential == credential:
                result = _submit(sender, prepared, message, dispatch)
    dispatch.status = result
    if result == "failed" and link and not _sandbox():
        from .models import PublicLink
        from .quote_review import _hash
        token = link.rsplit("#" if doc.kind == "quote" else "/", 1)[1]
        scoped(PublicLink).filter_by(invoice_id=doc.id, token_hash=_hash(token, doc.kind == "quote")).update(
            {PublicLink.revoked: True})
    archive = None
    if result in ("accepted", "partial"):
        dispatch.sent_at = utcnow()
        if sender.sent_host and not _sandbox():
            from .sent_mail import connection
            archive = connection(sender)
            dispatch.sent_copy = "unconfirmed"
    primary_sent = result == "accepted" or result == "partial" and any(
        address not in dispatch.failures for address in dispatch.to_addresses)
    if primary_sent and doc.delivery_status == "unsent":
        doc.delivery_status = "sent"
    if automatic and rule.claim == fingerprint:
        rule.claim = None
        if result == "accepted" and rule.level < rule.last_level:
            rule.next_date = row.due_date + timedelta(days=rule.days)
            rule.level += 1
    audit("email_" + result, invoice=doc, details={"automatic": automatic, "reminder": dispatch.reminder_id,
                                                  "delivery_id": dispatch.id})
    db.session.commit()
    # SMTP is final. A mailbox outage must never undo a send or initiate a retry.
    if archive:
        from .sent_mail import save_copy
        if save_copy(archive, message, prepared.bcc):
            dispatch.sent_copy = "saved"
            db.session.commit()
    return dispatch


def run_followups():
    """A failed or ambiguous submission always stops escalation."""
    from .automations import AutomationSettings
    from .demo import DemoSession

    app = current_app._get_current_object()
    today = business_today()
    with app.app_context():
        jobs = db.session.execute(db.select(FollowUp.organization_id, FollowUp.invoice_id, FollowUp.owner_id,
                                            FollowUp.next_date, FollowUp.level).where(
            FollowUp.next_date <= today, ~FollowUp.organization_id.in_(db.select(DemoSession.organization_id)),
            ~FollowUp.organization_id.in_(db.select(AutomationSettings.organization_id)
                                           .where(AutomationSettings.paused.is_(True))),
        ).order_by(FollowUp.next_date, FollowUp.invoice_id).limit(100)).all()
    accepted = 0
    for oid, doc_id, uid, scheduled, level in jobs:
        with app.app_context(), app.test_request_context(
                "/automations/followups", base_url=app.config.get("PUBLIC_URL") or "http://localhost", method="POST"):
            try:
                owner = User.query.join(Membership, Membership.user_id == User.id).filter(
                    User.id == uid, Membership.organization_id == oid, Membership.role == "owner",
                    User.disabled_at.is_(None), User.email_verified_at.is_not(None)).first()
                if not owner or not login_user(owner):
                    FollowUp.query.filter_by(organization_id=oid, invoice_id=doc_id, owner_id=uid).update(
                        {FollowUp.next_date: None})
                    db.session.commit()
                    continue
                session["organization_id"] = oid
                require_write(owner=True)
                settings = _settings(lock=True)
                if settings and settings.paused:
                    continue
                doc = scoped(Invoice).filter_by(id=doc_id).with_for_update().one()
                rule = scoped(FollowUp).filter_by(invoice_id=doc_id, owner_id=uid).filter(
                    FollowUp.next_date <= today).with_for_update().one_or_none()
                if not rule:
                    continue
                rule.next_date = None
                if (doc.state != "issued" or doc.filing != "active" or doc.balance <= 0
                        or doc.delivery_status not in ("sent", "viewed") or rule.level != doc.reminder_count + 1
                        or not scoped(Mailbox).first()):
                    db.session.commit()
                    continue
                letter_row = reminders.create(doc, {"level": rule.level, "version": doc.version, "fee": "0"},
                                              automatic=True)
                result = send(doc.id, {"version": doc.version, "reminder_id": letter_row.id},
                              f"reminder:{doc.id}:{rule.level}", automatic=True)
                accepted += result.status == "accepted"
            except Exception:  # isolate failures to this invoice
                db.session.rollback()
                app.logger.warning("Automatic reminder blocked for workspace %d invoice %d", oid, doc_id)
                # A permanently unrenderable letter must not occupy a scheduler slot forever.
                if FollowUp.query.filter_by(organization_id=oid, invoice_id=doc_id, owner_id=uid,
                                            next_date=scheduled, level=level).update({FollowUp.next_date: None}):
                    audit("followup_blocked", organization_id=oid, public=True, details={"invoice": doc_id})
                db.session.commit()
    return accepted
