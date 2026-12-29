"""Issued document actions, user-managed mail drafts and revocable links."""

from decimal import Decimal
from email import policy
from email.message import EmailMessage
from io import BytesIO

from flask import abort, g, jsonify, request, send_file
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from .access import audit, membership, org_id, require_module, require_write, scoped
from .api import bp, commit_invoice, must_be, payload, version_check
from .document_email import compose_document, message_text
from .extensions import db, limiter
from .models import AuditEvent, Invoice, InvoiceRevision, Membership, PublicLink
from .payment_service import manual_credits, register_payment
from .quote_review import email_share_url, public, signed_decision  # noqa: F401 (registered by the app factory)
from .services import (
    QUOTE_KEY_PREFIX, conversion_key, create_draft, get_invoice, invoice_attachments, record_issuance,
    serialize_invoice, workspace_document,
)
from .validation import email, text

# Allow room for MIME encoding on mail servers with a 25 MB message limit.
MAX_EMAIL_FILES = 17 * 1024 * 1024


def _revoke(invoice):
    scoped(PublicLink).filter_by(invoice_id=invoice.id, revoked=False).update({"revoked": True})


def _discard_draft(invoice):
    """Release billable time and abandoned corrections, retaining the audit trail."""
    from .projects import TimeEntry

    # SQLAlchemy would also detach or delete related rows on a corrupt foreign key.
    if invoice.payments or any(row.organization_id != invoice.organization_id
                               for rows in (invoice.items, invoice.attachments, invoice.history)
                               for row in rows):
        abort(409, "This draft has inconsistent records and cannot be deleted.")
    correction = scoped(InvoiceRevision).filter_by(replacement_id=invoice.id).one_or_none()
    if correction:
        audit("correction_discarded", invoice=get_invoice(correction.original_id),
              details={"detail": invoice.number})
        db.session.delete(correction)
    scoped(TimeEntry).filter_by(invoice_id=invoice.id).update(
        {TimeEntry.invoice_id: None, TimeEntry.version: TimeEntry.version + 1},
        synchronize_session=False,
    )
    for file in invoice_attachments(invoice):
        db.session.delete(file)
    for event in invoice.history:
        event.details = {**event.details, "invoice_number": invoice.number, "kind": invoice.kind}
    audit("draft_deleted", details={"number": invoice.number, "kind": invoice.kind, "invoice_id": invoice.id})
    db.session.delete(invoice)


def _pause_billing(invoice):
    if invoice.kind == "invoice":
        from .automations import pause_schedule
        from .delivery import stop_followup
        pause_schedule(invoice)
        stop_followup(invoice)


def file_invoice(invoice, action, data):
    """Caller supplies a locked, authorized document and commits the transaction."""
    from .integrations import ApiInvoice

    if set(data) - {"version"}:
        raise ValueError("Only the current document version is required.")
    version_check(invoice, data)
    if action == "archive" and invoice.filing == "active":
        invoice.filing = "archived"
        audit("archived", invoice=invoice)
    elif action == "restore" and invoice.filing in {"archived", "trash"}:
        invoice.filing = "active"
        audit("restored", invoice=invoice)
    elif action == "delete" and invoice.filing != "trash":
        # Preserve API idempotency bindings and every issued/cancelled record.
        if invoice.state == "draft" and not scoped(ApiInvoice).filter_by(invoice_id=invoice.id).first():
            _discard_draft(invoice)
            return "deleted"
        _revoke(invoice)
        invoice.filing = "trash"
        audit("trashed", invoice=invoice)
    else:
        abort(409, "This action is unavailable. Reload the list.")
    if invoice.state == "issued":
        # Older archives may still have active rules. Never restart them by
        # restoring the document before the scheduler has inspected it.
        _pause_billing(invoice)
    db.session.flush()
    return invoice.filing


@bp.post("/invoices/<int:invoice_id>/archive", defaults={"action": "archive"})
@bp.post("/invoices/<int:invoice_id>/restore", defaults={"action": "restore"})
@bp.delete("/invoices/<int:invoice_id>", defaults={"action": "delete"})
def file_document(invoice_id, action):
    # Serialize against a simultaneous permission change or invoice issuance.
    member = membership()
    scoped(Membership).filter_by(user_id=member.user_id).populate_existing().with_for_update().first_or_404()
    invoice = scoped(Invoice).filter_by(id=invoice_id).with_for_update().first_or_404()
    require_module(invoice.kind + "s")
    require_write(owner=invoice.state != "draft" and (action == "delete" or invoice.filing == "trash"))
    filing = file_invoice(invoice, action, payload())
    db.session.commit()
    return jsonify(id=invoice_id, filing=filing)


def _cancel(invoice, reason):
    must_be(invoice, "issued")
    if invoice.credited:
        abort(409, "An invoice with credit notes cannot be cancelled.")
    if invoice.paid:
        abort(409, "Cannot cancel an invoice with recorded payments.")
    invoice.state = "cancelled"
    _pause_billing(invoice)
    if (invoice.client_id or "").startswith(QUOTE_KEY_PREFIX):
        invoice.client_id = None
    _revoke(invoice)
    audit("cancelled", invoice=invoice, details={"detail": reason})


@bp.post("/invoices/<int:invoice_id>/issue")
def issue(invoice_id):
    invoice = get_invoice(invoice_id)
    from .api_protocol import retry, record
    data = payload()
    marker = retry(data)
    if marker and marker.records:
        return jsonify(workspace_document(invoice))
    version_check(invoice, data)
    issue_document(invoice)
    record(marker, [invoice.id])
    return commit_invoice(invoice)


def issue_document(invoice):
    """Apply the same checks and transitions to UI and API issuance."""
    from .rendering import render_invoice_pdf, validate_document

    must_be(invoice, "draft")
    data = serialize_invoice(invoice)
    if not data["title"] or not invoice.business.get("name"):
        raise ValueError("Add a document title and your business name.")
    if not invoice.customer or not invoice.customer.get("name"):
        raise ValueError("Select a customer to issue this document.")
    if invoice.due_date < invoice.issue_date:
        raise ValueError("Due date cannot precede the issue date.")
    if not invoice.items or any(not item.name or item.quantity <= 0 for item in invoice.items):
        raise ValueError("Complete at least one item. Every item needs a name and positive quantity.")
    if data["discount_type"] == "fixed" and invoice.discount > Decimal(data["totals"]["subtotal"]):
        raise ValueError("Discount exceeds the item subtotal.")
    validate_document(data)
    if any(a["append_to_pdf"] for a in data["attachments"]):
        # Verify every selected page before making the document immutable.
        render_invoice_pdf(invoice)
    revision = scoped(InvoiceRevision).filter_by(replacement_id=invoice.id).first()
    if revision:
        original = get_invoice(revision.original_id)
        if original.state == "issued":
            key = original.client_id
            _cancel(original, f"{revision.reason} ({invoice.number})")
            if (key or "").startswith(QUOTE_KEY_PREFIX):
                # Free the unique key before associating the issued correction.
                db.session.flush()
                invoice.client_id = key
    # Freeze the validated value if the business moved since this draft was created.
    if invoice.branding.get("swiss_qr") and not data["branding"]["swiss_qr"]:
        invoice.branding = {**invoice.branding, "swiss_qr": False}
    record_issuance(invoice)


def _locked_quote(invoice_id):
    require_module("quotes")
    query = scoped(Invoice).filter_by(id=invoice_id, kind="quote")
    if db.engine.dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. Acquire the writer lock before reading
        # the decision or allocating the next invoice number.
        query.update({Invoice.updated_at: Invoice.updated_at}, synchronize_session=False)
    return query.populate_existing().with_for_update().first_or_404()


@bp.post("/invoices/<int:invoice_id>/quote-decision")
def quote_decision(invoice_id):
    from .automations import accepted_by_owner, auto_quote_enabled

    data = payload()
    decision = data.get("decision")
    if decision not in ("accepted", "declined", "awaiting") or set(data) - {"decision", "version"}:
        raise ValueError("Invalid customer response.")
    prepare_draft = decision == "accepted" and auto_quote_enabled()
    quote = _locked_quote(invoice_id)
    must_be(quote, "issued")
    version_check(quote, data)
    if quote.options.get("quote_decision", "awaiting") != decision:
        if signed_decision(quote):
            abort(409, "A signed acceptance cannot be changed. Issue a correction instead.")
        options = dict(quote.options)
        options.pop("quote_decision", None)
        if decision != "awaiting":
            options["quote_decision"] = decision
        quote.options = options
        audit("quote_" + decision, invoice=quote)
        if prepare_draft:
            accepted_by_owner(quote)
    return commit_invoice(quote)


@bp.get("/invoices/<int:invoice_id>/signed-quote.pdf")
@limiter.limit("20 per minute")
def signed_quote(invoice_id):
    from .quote_review import accepted_download

    return accepted_download(invoice_id)


def _convert_quote(invoice_id):
    require_module("invoices")
    quote = _locked_quote(invoice_id)
    if quote.state == "draft":
        must_be(quote, "draft")
        return commit_invoice(create_draft("invoice", source=quote))
    must_be(quote, "issued")
    key = conversion_key(quote.id)

    def existing():
        return scoped(Invoice).filter_by(kind="invoice", client_id=key).one_or_none()

    linked = existing()
    if linked:
        return jsonify(workspace_document(linked))
    if quote.options.get("quote_decision") == "declined":
        abort(409, "This quote was declined. Update the customer response first.")
    try:
        return commit_invoice(create_draft("invoice", client_id=key, source=quote))
    except IntegrityError:
        db.session.rollback()
        linked = existing()
        if linked:
            return jsonify(workspace_document(linked))
        raise


@bp.post("/invoices/<int:invoice_id>/duplicate")
def duplicate(invoice_id):
    source = get_invoice(invoice_id)
    data = payload() if request.content_length else {}
    kind = data.get("kind", source.kind)
    if source.kind == "quote" and kind == "invoice":
        return _convert_quote(invoice_id)
    return commit_invoice(create_draft(kind, source=source))


@bp.post("/invoices/<int:invoice_id>/revise")
def revise(invoice_id):
    source = scoped(Invoice).filter_by(id=invoice_id).with_for_update().first_or_404()
    must_be(source, "issued")
    if source.credited:
        abort(409, "An invoice with credit notes cannot be replaced.")
    if source.paid:
        abort(409, "Invoices with recorded payments cannot be revised.")
    reason = text(payload().get("reason"), "reason", required=True, maximum=500)
    if scoped(InvoiceRevision).filter_by(original_id=source.id).first():
        abort(409, "A correction already exists.")
    invoice = create_draft(source.kind, source=source)
    db.session.add(InvoiceRevision(organization_id=org_id(), original_id=source.id,
                                   replacement_id=invoice.id, reason=reason))
    audit("revision_started", invoice=source, details={"detail": f"{invoice.number} · {reason}"})
    audit("revision", invoice=invoice, details={"detail": f"{source.number} · {reason}"})
    return commit_invoice(invoice)


@bp.post("/invoices/<int:invoice_id>/cancel")
def cancel(invoice_id):
    invoice = scoped(Invoice).filter_by(id=invoice_id).with_for_update().first_or_404()
    _cancel(invoice, text(payload().get("reason"), "reason", required=True, maximum=500))
    return commit_invoice(invoice)


@bp.post("/invoices/<int:invoice_id>/payments")
def add_payment(invoice_id):
    invoice = scoped(Invoice).filter_by(id=invoice_id).with_for_update().first_or_404()
    must_be(invoice, "issued")
    data = payload()
    retry = None
    if "workspace_api_key" in g and "Idempotency-Key" in request.headers:
        from .integrations import _body_hash, _idempotency_hash

        # Authentication locks the API key and this handler locks the invoice.
        # The payment and its retry marker commit in the same transaction.
        token, digest = retry = _idempotency_hash(), _body_hash(data)
        previous = scoped(AuditEvent).filter_by(action="payment", invoice_id=invoice.id).filter(
            AuditEvent.details["api_key_id"].as_integer() == g.integration_key_id,
            AuditEvent.details["request_hash"].as_string() == token,
        ).first()
        if previous:
            if previous.details["body_hash"] != digest:
                abort(409, "This payment request ID has already been used.")
            g.replayed = True
            return jsonify(workspace_document(invoice))
    if "version" in data:
        version_check(invoice, data)
    if {"reversal_of", "reverses_id", "reversal", "reversed"} & data.keys():
        raise ValueError("A manual payment cannot reverse a transaction.")
    register_payment(invoice, data, retry=retry)
    return commit_invoice(invoice)


@bp.post("/invoices/<int:invoice_id>/payments/<int:payment_id>/correct")
def correct_payment(invoice_id, payment_id):
    # Lock the grant and invoice before rechecking eligibility. A correction
    # appends a full offset today and never mutates the original booking.
    require_write(owner=True)
    invoice = scoped(Invoice).filter_by(id=invoice_id).with_for_update().first_or_404()
    must_be(invoice, "issued")
    data = payload()
    if set(data) != {"version", "reason"}:
        raise ValueError("Provide the current document version and a reason for this correction.")
    version_check(invoice, data)
    reason = text(data["reason"], "reason", maximum=240, required=True)
    payment = manual_credits(invoice).filter_by(id=payment_id).with_for_update().first()
    if payment is None:
        abort(409, "This payment cannot be corrected. Reload the invoice.")
    register_payment(invoice, {
        "amount": payment.amount, "method": payment.method, "reference": reason,
    }, reversal_of=payment, correction_reason=reason)
    return commit_invoice(invoice)


@bp.post("/invoices/<int:invoice_id>/email-draft")
@limiter.limit("10 per minute")
def email_draft(invoice_id):
    """Download a local draft. Never contact a mail service or mark it sent."""
    invoice = get_invoice(invoice_id)
    if invoice.filing == "trash":
        abort(409, "Restore this document first.")
    data = payload()
    if invoice.state == "draft" and "version" not in data:
        abort(409, "Save the current draft before sharing.")
    if invoice.state != "draft":
        must_be(invoice, "issued")
    return local_draft(invoice, data)


def local_draft(invoice, data, row=None):
    from .reminders import pdf_bytes
    from .rendering import render_invoice_pdf

    if "integration_key_id" in g and ("version" not in data or set(data) - {"version", "email", "subject", "body"}):
        raise ValueError("Provide version and optionally email, subject and body.")
    if "version" in data:
        version_check(invoice, data)
    address = data.get("email")
    recipient = email(address) if address else None
    content = message_text(compose_document(invoice, row), data)
    return message_file(
        number=invoice.number, kind=invoice.kind, recipient=recipient, **content,
        pdf=pdf_bytes(invoice, row) if row else render_invoice_pdf(invoice),
        separate=[] if row else [a for a in invoice_attachments(invoice) if not a.append_to_pdf],
        suffix=f"-reminder-{row.level}" if row else "",
    )


def message_file(*, number, kind, subject, body, recipient, pdf, separate=(), suffix=""):
    """Build an unsent local email with the actual rendered file and no public URL."""
    if len(pdf) + sum(len(a.content) for a in separate) > MAX_EMAIL_FILES:
        raise ValueError("Email attachments exceed 17 MB. Download your files separately.")
    message = EmailMessage(policy=policy.SMTP)
    message["X-Unsent"] = "1"
    if recipient:
        message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body, cte="quoted-printable")
    filename = (secure_filename(number) or kind) + suffix
    message.add_attachment(pdf, maintype="application", subtype="pdf", filename=filename + ".pdf")
    for attachment in separate:
        main, sub = attachment.mime_type.split("/")
        message.add_attachment(attachment.content, maintype=main, subtype=sub, filename=attachment.name)
    return send_file(BytesIO(message.as_bytes()), mimetype="message/rfc822", as_attachment=True,
                     download_name=filename + ".eml", conditional=False)


@bp.post("/invoices/<int:invoice_id>/mark-sent")
def mark_sent(invoice_id):
    # Opening an app or closing a share sheet provides no proof of delivery.
    invoice = scoped(Invoice).filter_by(id=invoice_id).with_for_update().first_or_404()
    must_be(invoice, "issued")
    version_check(invoice, payload())
    if invoice.delivery_status == "unsent":
        invoice.delivery_status = "sent"
        audit("marked_sent", invoice=invoice)
    return commit_invoice(invoice)


@bp.route("/invoices/<int:invoice_id>/share", methods=["POST", "DELETE"])
@limiter.limit("30 per minute")
def share(invoice_id):
    invoice = scoped(Invoice).filter_by(id=invoice_id).with_for_update().first_or_404()
    must_be(invoice, "issued")
    _revoke(invoice)
    if request.method == "DELETE":
        audit("link_revoked", invoice=invoice)
        db.session.commit()
        return jsonify(ok=True)
    url = email_share_url(invoice)
    audit("shared", invoice=invoice)
    db.session.commit()
    return jsonify(url=url)
