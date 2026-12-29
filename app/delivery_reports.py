"""Correlate SMTP DSNs imported by a trusted mailbox integration.

Only the RFC 3464 message/delivery-status part is accepted. Joju never reads the
mailbox or stores free text, MIME attachments or diagnostic replies.
"""
from email.parser import HeaderParser
import hmac
import re

from flask import abort, current_app

from .access import audit, scoped
from .delivery import Delivery, stop_followup
from .extensions import db
from .models import Invoice


def envelope_id(attempt):
    # The SMTP envelope is not an email header. This value is visible to the
    # configured provider, but not in the API, submitted PDF or BCC list.
    secret = current_app.secret_key
    if isinstance(secret, str):
        secret = secret.encode()
    value = f"joju:dsn:v1:{attempt.organization_id}:{attempt.id}:{attempt.request_hash}".encode()
    return f"joju-{attempt.id}-" + hmac.digest(secret, value, "sha256").hex()[:32]


def _field(headers, name):
    values = headers.get_all(name, [])
    if len(values) != 1:
        raise ValueError("Missing or ambiguous DSN field.")
    return values[0].strip()


def _failures(attempt, report):
    if not isinstance(report, str) or not 1 <= len(report) <= 32768:
        raise ValueError("Provide the message/delivery-status part, up to 32768 characters.")
    blocks = re.split(r"\n{2,}", report.strip().replace("\r\n", "\n"))
    if not 2 <= len(blocks) <= 12:
        raise ValueError("Provide the message/delivery-status part only.")
    parser = HeaderParser()
    headers = parser.parsestr(blocks[0])
    token = _field(headers, "Original-Envelope-Id")
    if (not _field(headers, "Reporting-MTA") or not token.isascii()
            or not hmac.compare_digest(token, envelope_id(attempt))):
        raise ValueError("The report does not match this delivery.")
    recipients = {addr.casefold(): addr for addr in (*attempt.to_addresses, *(attempt.cc or []), *(attempt.bcc or []))}
    for block in blocks[1:]:
        fields = parser.parsestr(block)
        if _field(fields, "Action").lower() != "failed":
            continue
        code = _field(fields, "Status")
        kind, _, address = _field(fields, "Final-Recipient").partition(";")
        exact = recipients.get(address.strip().casefold())
        if not exact or kind.lower().strip() != "rfc822" or not re.fullmatch(r"5\.\d{1,3}\.\d{1,3}", code):
            raise ValueError("Expected an original recipient and permanent failure status.")
        yield exact, code


def record_bounce(delivery_id, report):
    first = scoped(Delivery).filter_by(id=delivery_id).with_entities(Delivery.invoice_id).first_or_404()
    doc = scoped(Invoice).filter_by(id=first.invoice_id).with_for_update().first_or_404()
    row = scoped(Delivery).filter_by(id=delivery_id, invoice_id=doc.id).with_for_update().first_or_404()
    if not row.dsn_requested or row.status == "failed":
        abort(409, "This delivery cannot receive a failure report.")
    failures = dict(_failures(row, report))
    if not failures:
        raise ValueError("No permanent failures in this delivery report.")
    previous = row.failures or {}
    new = {addr: status for addr, status in failures.items() if addr not in previous}
    if new:
        row.failures = {**previous, **new}
        if all(address in row.failures for address in row.to_addresses):
            row.status = "bounced"
        elif row.status == "accepted":
            row.status = "partial"
        if (doc.customer or {}).get("email", "").casefold() in {address.casefold() for address in new}:
            stop_followup(doc)
        audit("email_bounced", invoice=doc, details={"delivery_id": row.id})
        db.session.flush()
    return {"id": row.id, "status": row.status}
