"""Apply payments and full reversals inside the caller's transaction."""

from flask import abort

from .access import audit, org_id, require_module, require_write, scoped
from .extensions import db
from .finance import money, number
from .i18n import business_today
from .models import BankPosting, Payment
from .validation import iso_date, text


def manual_credits(invoice):
    """Only unreversed credits outside bank reconciliation can be corrected by hand."""
    bank = scoped(BankPosting).with_entities(BankPosting.payment_id)
    return scoped(Payment).filter(
        Payment.invoice_id == invoice.id, Payment.reverses_id.is_(None),
        Payment.amount <= invoice.received,
        ~Payment.reversal.has(), ~Payment.id.in_(bank),
    )


def allocate_cash(invoice, received):
    """Principal first, then fees. Any excess remains due back to the customer."""
    invoice.fees_paid = min(invoice.reminder_fees, max(0, received - (invoice.total - invoice.credited)))
    invoice.paid = received - invoice.fees_paid


def register_payment(invoice, data, *, reversal_of=None, correction_reason=None, retry=None):
    """The caller locks the invoice and, for reversals, identifies the original payment.

    Accept positive amounts only. A reversal appends a compensating entry so the
    original payment and its booking date are preserved. Never commit here.
    """
    require_write()
    require_module("payments")
    require_module("invoices")
    oid = org_id()
    if invoice.organization_id != oid:
        abort(404)
    if invoice.state != "issued":
        abort(409, "This action requires a document in the issued state.")
    if invoice.kind != "invoice":
        raise ValueError("Only invoices can receive payments.")
    if data.get("currency", invoice.currency) != invoice.currency:
        raise ValueError("The payment currency must match the invoice.")
    today = business_today()
    when = iso_date(data.get("date", today.isoformat()), "payment")
    if when > today:
        raise ValueError("Payments cannot be dated in the future.")
    amount = money(data.get("amount"), invoice.currency)
    if reversal_of is None:
        if amount <= 0 or amount > invoice.balance:
            raise ValueError("Enter a positive payment up to the balance due.")
    else:
        if (not reversal_of.id or reversal_of.organization_id != oid
                or reversal_of.invoice_id != invoice.id):
            abort(404)
        if reversal_of.reversal is not None or reversal_of.reverses_id is not None:
            abort(409, "This payment cannot be reversed again.")
        if amount <= 0 or amount != reversal_of.amount or amount > invoice.received:
            raise ValueError("A reversal must match the original payment in full.")
        if when < reversal_of.date:
            raise ValueError("A reversal cannot predate its payment.")
        amount = -amount

    payment = Payment(
        organization_id=oid, invoice=invoice, amount=amount, date=when,
        method=text(data.get("method", "Bank transfer"), "method", maximum=80, required=True),
        reference=text(data.get("reference"), "reference"),
        reverses_id=reversal_of.id if reversal_of is not None else None,
    )
    # Principal is always covered first, including when an earlier payment is
    # reversed after later payments have already covered some reminder fees.
    previously_settled = invoice.balance <= 0
    allocate_cash(invoice, invoice.received + amount)
    db.session.add(payment)
    if invoice.balance <= 0 or previously_settled:
        # A later reversal must never silently re-enable collection emails.
        from .delivery import stop_followup
        stop_followup(invoice)
    if reversal_of is not None:
        # A later row in this transaction must see the reversal before commit.
        reversal_of.reversal = payment
    details = {"detail": f"{invoice.currency} {number(amount)}"}
    if retry:
        details["request_hash"], details["body_hash"] = retry
    if reversal_of is not None:
        details["reverses_id"] = reversal_of.id
        if correction_reason:
            details["detail"] += f" · {correction_reason}"
    audit("payment_reversed" if reversal_of is not None else "payment", invoice=invoice, details=details)
    return payment
