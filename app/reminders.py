"""Immutable payment reminders for an issued invoice. No timers or mail delivery."""

from datetime import date, timedelta

from flask import abort, jsonify, request, url_for

from .access import audit, scoped
from .api import bp, payload, version_check
from .extensions import db, limiter
from .finance import PRECISIONS, decimal
from .i18n import business_today
from .models import Invoice, InvoiceReminder
from .rendering import _download, render_pdf, validate_document
from .services import as_utc
from .validation import BRANDING, integer, iso_date, text

_LETTERS = {
    "de": (
        ("1. Mahnung", "Guten Tag\n\nFür die oben genannte Rechnung ist noch ein Betrag offen. "
         "Bitte überweisen Sie den offenen Betrag bis zum angegebenen Zahlungstermin. "
         "Falls Sie bereits bezahlt haben, betrachten Sie diese Erinnerung bitte als gegenstandslos.\n\nFreundliche Grüsse"),
        ("2. Mahnung", "Guten Tag\n\nTrotz unserer ersten Mahnung ist die oben genannte Rechnung noch nicht vollständig bezahlt. "
         "Bitte begleichen Sie den offenen Betrag bis zum angegebenen Zahlungstermin. "
         "Bei Fragen zur Rechnung melden Sie sich bitte bei uns.\n\nFreundliche Grüsse"),
        ("Letzte Mahnung", "Guten Tag\n\nDie oben genannte Rechnung ist weiterhin offen. "
         "Wir bitten Sie letztmals, den ausstehenden Betrag bis zum angegebenen Zahlungstermin zu überweisen. "
         "Sollte die Zahlung ausbleiben, behalten wir uns weitere Schritte vor.\n\nFreundliche Grüsse"),
    ),
    "fr": (
        ("1er rappel", "Madame, Monsieur,\n\nLa facture ci-dessus présente un solde ouvert. "
         "Merci de le régler avant la date indiquée. Si vous avez déjà effectué le paiement, "
         "veuillez ne pas tenir compte de ce rappel.\n\nMeilleures salutations"),
        ("2e rappel", "Madame, Monsieur,\n\nMalgré notre premier rappel, la facture ci-dessus reste en partie ou en totalité impayée. "
         "Merci de régler le solde dans le délai indiqué. Pour toute question, veuillez nous contacter.\n\nMeilleures salutations"),
        ("Dernier rappel", "Madame, Monsieur,\n\nLe solde de la facture ci-dessus reste dû. "
         "Nous vous demandons une dernière fois de le régler dans le délai indiqué. "
         "À défaut, nous nous réservons le droit d’entreprendre d’autres démarches.\n\nMeilleures salutations"),
    ),
    "it": (
        ("Primo sollecito", "Gentili signore e signori,\n\nLa fattura indicata sopra presenta ancora un saldo aperto. "
         "Vi preghiamo di saldarlo entro la data indicata. Se avete già effettuato il pagamento, "
         "vi invitiamo a ignorare questo sollecito.\n\nCordiali saluti"),
        ("Secondo sollecito", "Gentili signore e signori,\n\nNonostante il primo sollecito, la fattura indicata sopra non risulta ancora saldata. "
         "Vi preghiamo di versare il saldo entro la data indicata. Per qualsiasi domanda, contattateci.\n\nCordiali saluti"),
        ("Ultimo sollecito", "Gentili signore e signori,\n\nLa fattura indicata sopra risulta ancora aperta. "
         "Vi chiediamo per l’ultima volta di versare il saldo entro la data indicata. "
         "In caso di mancato pagamento, ci riserviamo di intraprendere ulteriori azioni.\n\nCordiali saluti"),
    ),
    "en": (
        ("First reminder", "Hello,\n\nThere is an outstanding balance on the invoice above. "
         "Please pay the remaining amount by the date shown. If you have already paid, please disregard this reminder.\n\nKind regards"),
        ("Second reminder", "Hello,\n\nWe have yet to receive full payment for the invoice above following our first reminder. "
         "Please pay the remaining balance by the date shown. If you have any questions, please contact us.\n\nKind regards"),
        ("Final reminder", "Hello,\n\nThe invoice above remains outstanding. "
         "This is our final request for payment by the date shown. "
         "If the balance remains unpaid, we may take further steps to recover it.\n\nKind regards"),
    ),
}


def _defaults(invoice, today, previous):
    start = max(today, invoice.due_date, previous.due_date if previous else today)
    for level, ((title, body), days) in enumerate(zip(_LETTERS[invoice.options["language"]], (10, 7, 5)), 1):
        due = start + timedelta(days=min(days, (date.max - start).days))
        yield {"level": level, "title": title, "body": body, "due_date": due.isoformat()}


def letters(invoice):
    return InvoiceReminder.query.filter_by(
        invoice_id=invoice.id, organization_id=invoice.organization_id,
    ).order_by(InvoiceReminder.level)


def _next(invoice):
    if (invoice.kind == "invoice" and invoice.state == "issued" and invoice.filing != "trash"
            and invoice.balance > 0 and invoice.reminder_count < 3):
        return invoice.reminder_count + 1
    return None


def _amount(invoice, value):
    return format(value, f".{PRECISIONS[invoice.currency]}f")


def _balance(invoice, row):
    return _amount(invoice, invoice.total - row.credited + row.previous_fees + row.fee - row.received)


def entry(invoice, row, endpoint):
    return {
        "id": row.id, "level": row.level, "title": row.title, "body": row.body,
        "issued_on": row.issued_on.isoformat(), "created_at": as_utc(row.created_at),
        "due_date": row.due_date.isoformat(), "fee": _amount(invoice, row.fee),
        "previous_fees": _amount(invoice, row.previous_fees), "received": _amount(invoice, row.received),
        **({"credited": _amount(invoice, row.credited)} if row.credited else {}),
        "balance": _balance(invoice, row), "currency": invoice.currency, "number": invoice.number,
        "pdf_url": url_for(endpoint, invoice_id=invoice.id, reminder_id=row.id),
    }


def listing(invoice, endpoint="api.reminder_pdf"):
    if invoice.kind != "invoice":
        abort(409, "Only invoices have payment reminders.")
    today = business_today()
    history = letters(invoice).all()
    return {
        "history": [entry(invoice, row, endpoint) for row in history],
        "defaults": list(_defaults(invoice, today, history[-1] if history else None)), "today": today.isoformat(),
        "balance": _amount(invoice, invoice.balance), "fees": _amount(invoice, invoice.reminder_fees),
        "next_level": _next(invoice), "version": invoice.version, "currency": invoice.currency,
    }


def _document(invoice, row):
    # No queries for line items, attachments, payments or later activity.
    return {
        **invoice.options, "kind": "invoice", "number": invoice.number, "currency": invoice.currency,
        "issue_date": invoice.issue_date.isoformat(), "due_date": row.due_date.isoformat(),
        "customer": invoice.customer, "business": invoice.business, "branding": {**BRANDING, **invoice.branding},
        "title": row.title, "state": "issued", "status": "issued", "items": [], "notes": "", "conditions": "",
        "reminder": row, "totals": {
            "total": _amount(invoice, invoice.total), "balance": _balance(invoice, row), "taxes": [],
        },
    }


def create(invoice, data, *, request_hash=None, body_hash=None, automatic=False):
    if set(data) - {"level", "body", "due_date", "fee", "version"}:
        raise ValueError("Unknown reminder field.")
    level = integer(data.get("level"), "level", 1, 3)
    if _next(invoice) != level:
        abort(409, "Only the next reminder on an issued, unpaid invoice can be created.")
    if "version" in data or not request_hash:
        version_check(invoice, data)
    today = business_today()
    previous = letters(invoice).filter_by(level=level - 1).first() if level > 1 else None
    default = list(_defaults(invoice, today, previous))[level - 1]
    due = iso_date(data.get("due_date", default["due_date"]), "due")
    if due < today:
        raise ValueError("Choose a payment deadline of today or later.")
    fee = decimal(data.get("fee", "0"), scale=PRECISIONS[invoice.currency], maximum="999999.99", label="Fee")
    row = InvoiceReminder(
        invoice_id=invoice.id, organization_id=invoice.organization_id, level=level,
        title=default["title"], body=text(data.get("body", default["body"]), "body", required=True, maximum=1600),
        issued_on=today, due_date=due, fee=fee, previous_fees=invoice.reminder_fees,
        received=invoice.received, credited=invoice.credited, request_hash=request_hash, body_hash=body_hash,
    )
    if invoice.branding.get("swiss_qr"):
        validate_document(_document(invoice, row))
    invoice.reminder_count = level
    invoice.reminder_fees += fee
    if not automatic:
        from .delivery import stop_followup
        stop_followup(invoice)
    db.session.add(row)
    audit("reminder_created", invoice=invoice, details={"detail": row.title, "fee": _amount(invoice, fee)})
    db.session.flush()
    return row


def pdf_bytes(invoice, row):
    return render_pdf(_document(invoice, row))


def _require_current(invoice, row):
    if (invoice.state != "issued" or invoice.filing == "trash"
            or row.level != invoice.reminder_count or row.received != invoice.received
            or row.credited != invoice.credited):
        abort(409, "The reminder no longer reflects the current balance. Refresh the invoice.")


def download(invoice, reminder_id):
    row = letters(invoice).filter_by(id=reminder_id).first_or_404()
    if request.args.get("for_share") == "1":
        _require_current(invoice, row)
    return _download(pdf_bytes(invoice, row), f"{invoice.number}-reminder-{row.level}")


@bp.route("/invoices/<int:invoice_id>/reminders", methods=["GET", "POST"])
@limiter.limit("60 per minute")
def reminders(invoice_id):
    query = scoped(Invoice).filter_by(id=invoice_id)
    if request.method == "POST":
        invoice = query.with_for_update().first_or_404()
        create(invoice, payload())
        result = listing(invoice)
        db.session.commit()
        return jsonify(result), 201
    return jsonify(listing(query.first_or_404()))


@bp.get("/invoices/<int:invoice_id>/reminders/<int:reminder_id>/pdf")
@limiter.limit("30 per minute")
def reminder_pdf(invoice_id, reminder_id):
    return download(scoped(Invoice).filter_by(id=invoice_id).first_or_404(), reminder_id)


@bp.post("/invoices/<int:invoice_id>/reminders/<int:reminder_id>/email-draft")
@limiter.limit("10 per minute")
def reminder_draft(invoice_id, reminder_id):
    from .lifecycle import local_draft

    invoice = scoped(Invoice).filter_by(id=invoice_id, state="issued").first_or_404()
    row = letters(invoice).filter_by(id=reminder_id).first_or_404()
    _require_current(invoice, row)
    return local_draft(invoice, payload(), row)
