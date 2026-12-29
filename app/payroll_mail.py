"""Submit a saved payslip with explicit recipient confirmation, never a public link."""

import re
import smtplib
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from hashlib import sha256

from cryptography.fernet import InvalidToken
from flask import abort, g, jsonify, request
from flask_login import current_user

from . import company_smtp
from .access import audit, org_id, require_write, scoped
from .automations import _guard, _settings
from .delivery import Mailbox
from .extensions import db
from .mailbox import _eligible
from .models import User
from .payroll import (
    Employee,
    GeneratedPayslip,
    Payslip,
    PayslipDelivery,
    _payload,
    _profile,
    _tr,
    payslip_note,
)
from .services import as_utc
from .validation import email, integer


def _load(slip_id, generated, *, lock):
    require_write(owner=True)
    _eligible()
    if lock:
        if "integration_key_id" in g:
            _guard()
        else:
            _settings(lock=True)
        if not User.query.filter_by(id=current_user.id, disabled_at=None).filter(
                User.email_verified_at.is_not(None)).with_for_update().first():
            abort(403)
    _profile(lock=lock)

    def get(model, **filters):
        query = scoped(model).filter_by(**filters)
        return (query.populate_existing().with_for_update() if lock else query).first_or_404()

    doc = get(GeneratedPayslip if generated else Payslip, id=slip_id)
    if not generated and doc.voided_at:
        abort(409, "This payslip was voided.")
    employee = get(Employee, id=doc.employee_id)
    recipient = doc.snapshot["employee"].get("email")
    if not recipient or employee.archived or recipient != employee.details.get("email"):
        abort(409, _tr(
            "Check the employee email and create a new payslip.",
            "Prüfe die E-Mail-Adresse und erstelle eine neue Lohnabrechnung.",
            "Vérifiez l’e-mail de l’employé et créez une nouvelle fiche.",
            "Verifica l’e-mail del dipendente e crea una nuova busta paga.",
        ))
    return doc, email(recipient), get(Mailbox)


def _message(doc, sender, recipient):
    from .salary_pdf import render_slip, title

    lang = doc.snapshot["employee"]["language"]
    company = doc.snapshot["company"]["name"]
    pay = doc.snapshot["pay"]
    period = (f"{pay['start']} – {pay['end']}" if isinstance(doc, GeneratedPayslip)
              else doc.period_end.strftime("%Y-%m"))
    message = EmailMessage(policy=policy.SMTP)
    message["From"], message["To"] = sender, recipient
    message["Subject"] = f"{title(lang)} {period}"
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[1])
    message.set_content(payslip_note(lang, company), cte="quoted-printable")
    message.add_attachment(render_slip(doc), maintype="application", subtype="pdf",
                           filename=period.replace(" – ", "_") + ".pdf")
    return message


def deliver(slip_id, generated):
    writing = request.method == "POST"
    doc, recipient, box = _load(slip_id, generated, lock=writing)
    key = "generated_id" if generated else "payslip_id"
    ref = {key: slip_id}
    rows = scoped(PayslipDelivery).filter_by(**ref).order_by(PayslipDelivery.id.desc()).limit(10).all()
    latest = rows[0].id if rows else 0
    if not writing:
        return jsonify(sender=box.address, recipient=recipient, last_id=latest, history=[
            {"id": row.id, "sender": row.sender, "at": as_utc(row.created_at), "status": row.status} for row in rows
        ])

    api_key = g.get("integration_key_id")
    allowed = {"last_id", "confirm"}
    data = _payload(allowed if api_key else allowed | {"request_id", "expected_sender"})
    nonce = request.headers.get("Idempotency-Key") if api_key else data.get("request_id")
    if not isinstance(nonce, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", nonce):
        abort(422, "A request ID is required.")
    if data.get("confirm") != recipient:
        abort(422, "Confirm the employee email address on the payslip.")
    source = f"key:{api_key}" if api_key else f"user:{current_user.id}"
    request_hash = sha256(f"{source}:{nonce}".encode()).hexdigest()
    last = integer(data.get("last_id"), "last_id")
    prior = scoped(PayslipDelivery).filter_by(request_hash=request_hash).first()
    if prior:
        if getattr(prior, key) != slip_id or prior.last_id != last:
            abort(409, "Request ID already used.")
        return jsonify(id=prior.id, status=prior.status)
    if last != latest:
        abort(409, "Check the most recent submission before sending again.")
    if data.get("expected_sender", box.address) != box.address:
        abort(409, "The sending account changed. Reopen the message.")

    message = _message(doc, box.address, recipient)
    credential = box.credential
    row = PayslipDelivery(organization_id=org_id(), **ref, sender=box.address,
                          request_hash=request_hash, status="unknown", last_id=last)
    db.session.add(row)
    audit("payroll_email_requested", details=ref)
    # A retry can inspect the claim but cannot send again, even after a crash
    # or a lost DATA reply. No amounts or addresses in application logs.
    db.session.commit()
    if api_key:
        from .integrations import authenticate_key
        authenticate_key(scope="workspace")
    _, current_recipient, box = _load(slip_id, generated, lock=True)
    status = "failed"
    if current_recipient == recipient and box.credential == credential and box.address == row.sender:
        try:
            with company_smtp.authenticated(box) as client:
                status = "unknown"
                client.send_message(message)
                status = "accepted"
        except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused):
            status = "failed"
        except (OSError, InvalidToken, ValueError, UnicodeError):
            pass
    row.status = status
    audit("payroll_email_" + status, details=ref)
    db.session.commit()
    return jsonify(id=row.id, status=status)
