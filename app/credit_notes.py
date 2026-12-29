"""Issue immutable credits and record completed external refunds.

The sale and its payments remain intact. A credit reduces billed revenue, while
a refund reduces net cash only. Both serialize with payments on the invoice.
"""
from collections import defaultdict
from decimal import Decimal
from functools import partial

from flask import Blueprint, abort, g, jsonify, render_template, request

from .access import audit, membership, require_module, require_write, scoped
from .api import must_be, payload, version_check
from .extensions import db, limiter
from .finance import PRECISIONS, ZERO, credit_shares, money, number, split_taxes
from .i18n import business_today, format_date, format_decimal, translate
from .models import CreditNote, Invoice, InvoiceRevision, Payment, Refund
from .payment_service import allocate_cash
from .services import item_dict
from .validation import iso_date, object_data, text

bp = Blueprint("credit_notes", __name__, url_prefix="/api")


@bp.before_request
def authorize():
    membership()
    require_module("invoices")
    require_module("payments")
    if request.method == "POST":
        require_write(owner=True)


def _invoice(invoice_id, *, lock=False):
    query = scoped(Invoice).filter_by(id=invoice_id, kind="invoice")
    if lock:
        query = query.populate_existing().with_for_update()
    doc = query.first_or_404()
    must_be(doc, "issued")
    return doc


def _money(doc, value):
    return format(value, f".{PRECISIONS[doc.currency]}f")


def _entry(doc, row):
    result = dict(invoice_id=doc.id, invoice_number=doc.number, version=row.version,
                  date=row.date.isoformat(), currency=doc.currency, amount=_money(doc, row.amount),
                  refundable=_money(doc, row.refundable))
    if row.id:
        result["id"] = row.id
    if isinstance(row, CreditNote):
        result.update(number=row.number, reason=row.reason, lines=row.lines, taxes=row.taxes,
                      net=_money(doc, row.amount - row.tax), tax=_money(doc, row.tax),
                      balance=_money(doc, row.balance))
    else:
        result.update(method=row.method, reference=row.reference)
    return result


def _rows(model, doc):
    return scoped(model).filter_by(invoice_id=doc.id).order_by(model.id)


def _shares(doc, previous):
    if any(item.organization_id != doc.organization_id for item in doc.items):
        abort(409, "This invoice has inconsistent items.")
    shares = credit_shares({**doc.options, "currency": doc.currency, "discount": number(doc.discount),
                            "shipping": number(doc.shipping), "items": [item_dict(item) for item in doc.items]})
    credited = defaultdict(Decimal)
    for note in previous:
        for line in note.lines:
            credited[line["position"]] += Decimal(line["amount"])
    if sum(x[0] for x in shares.values()) != doc.total or sum(credited.values()) != doc.credited:
        abort(409, "This invoice has inconsistent totals. Reload the invoice.")
    names = [item.name for item in doc.items]
    names.append(translate(doc.options["language"], "Shipping", "Versand", "Livraison", "Spedizione"))
    return {i: (names[i - 1], gross, taxes, credited[i]) for i, (gross, taxes) in shares.items()
            if gross > credited[i]}


@bp.get("/invoices/<int:invoice_id>/credit-notes")
def listing(invoice_id):
    doc = _invoice(invoice_id)
    notes = _rows(CreditNote, doc).all()
    available = [dict(position=i, name=name, amount=_money(doc, gross - used))
                 for i, (name, gross, _, used) in _shares(doc, notes).items()]
    return jsonify(invoice_id=doc.id, number=doc.number, currency=doc.currency, version=doc.version,
                   balance=_money(doc, doc.balance), credited=_money(doc, doc.credited),
                   refunded=_money(doc, doc.refunded), refundable=_money(doc, doc.refundable),
                   available=available, credit_notes=[_entry(doc, row) for row in notes],
                   refunds=[_entry(doc, row) for row in _rows(Refund, doc)])


def _taxes(doc, values):
    return [dict(rate=number(rate), name=name, amount=_money(doc, amount))
            for (rate, name), amount in sorted(values.items())]


def _lines(doc, data, shares):
    if "lines" not in data:
        requested = {i: gross - used for i, (_, gross, _, used) in shares.items()}
    else:
        requested = {}
        if not isinstance(data["lines"], list) or not 1 <= len(data["lines"]) <= len(shares):
            raise ValueError("Choose one or more available invoice lines.")
        for line in data["lines"]:
            if set(object_data(line)) != {"position", "amount"}:
                raise ValueError("Each credit line requires a position and amount.")
            i = line["position"]
            if type(i) is not int or i not in shares or i in requested:
                raise ValueError("Use each available invoice position at most once.")
            requested[i] = money(line["amount"], doc.currency)

    lines, amounts = [], defaultdict(Decimal)
    for i, amount in sorted(requested.items()):
        name, gross, taxes, used = shares[i]
        if amount <= ZERO or amount > gross - used:
            raise ValueError(f"Enter an amount above zero up to {_money(doc, gross - used)} on line {i}.")
        before, after = split_taxes(gross, taxes, used), split_taxes(gross, taxes, used + amount)
        parts = {p: after[p] - before[p] for p in taxes}
        for p, share in parts.items():
            amounts[p] += share
        tax = sum(parts.values(), ZERO)
        lines.append(dict(position=i, name=name, amount=_money(doc, amount), tax=_money(doc, tax),
                          net=_money(doc, amount - tax), taxes=_taxes(doc, parts)))
    return dict(lines=lines, tax=sum(amounts.values(), ZERO), taxes=_taxes(doc, amounts),
                amount=sum(requested.values(), ZERO))


def _day(doc, data, earliest):
    today = business_today()
    day = iso_date(data.get("date", today.isoformat()), "adjustment")
    if not max(earliest, doc.issue_date) <= day <= today:
        raise ValueError("Use a date from the most recent related booking through today.")
    return day


def _credit(doc, data):
    if set(data) - {"version", "reason", "date", "lines"}:
        raise ValueError("Unknown credit note field.")
    if doc.total <= doc.credited:
        abort(409, "No amount remains available for credit.")
    if scoped(InvoiceRevision).filter_by(original_id=doc.id).first():
        abort(409, "Resolve the existing correction before issuing a credit note.")
    notes = _rows(CreditNote, doc).all()
    latest = notes[-1].date if notes else doc.issue_date
    date = _day(doc, data, latest)
    amounts = _lines(doc, data, _shares(doc, notes))
    due = doc.total_due - amounts["amount"] - doc.received
    return CreditNote(organization_id=doc.organization_id, invoice_id=doc.id, version=doc.version,
                      number=f"CN-{doc.number}-{len(notes) + 1:02}", date=date,
                      reason=text(data.get("reason"), "reason", maximum=500, required=True),
                      balance=max(ZERO, due), refundable=max(ZERO, -due), **amounts)


def _refund(doc, data):
    if set(data) - {"version", "amount", "date", "method", "reference"}:
        raise ValueError("Unknown refund field.")
    amount = money(data.get("amount"), doc.currency)
    if amount <= 0 or amount > doc.refundable:
        raise ValueError("Record a positive amount up to the refund due.")
    # Do not backdate a payout before the credit or cash that funds it.
    latest = max(_rows(model, doc).with_entities(db.func.max(model.date)).order_by(None).scalar()
                 or doc.issue_date for model in (CreditNote, Refund, Payment))
    return Refund(organization_id=doc.organization_id, invoice_id=doc.id,
                  method=text(data.get("method"), "method", required=True, maximum=80),
                  reference=text(data.get("reference"), "reference", required=True),
                  date=_day(doc, data, latest), amount=amount, refundable=doc.refundable - amount)


@bp.post("/invoices/<int:invoice_id>/credit-notes/preview")
def preview(invoice_id):
    doc, data = _invoice(invoice_id), payload()
    version_check(doc, data)
    return jsonify(_entry(doc, _credit(doc, data)))


def _record(invoice_id, model):
    from .delivery import stop_followup
    from .integrations import _body_hash, _idempotency_hash, check_amount_limit

    doc, data = _invoice(invoice_id, lock=True), payload()
    token = digest = None
    if "Idempotency-Key" in request.headers:
        token = _body_hash([g.get("integration_key_id"), _idempotency_hash()])
        digest = _body_hash(data)
        previous = _rows(model, doc).filter_by(request_hash=token).first()
        if previous:
            if digest != previous.body_hash:
                abort(409, "This idempotency key has already been used with another request.")
            g.replayed = True
            return jsonify(_entry(doc, previous))
    version_check(doc, data)
    row = _credit(doc, data) if model is CreditNote else _refund(doc, data)
    if g.get("workspace_api_key"):
        check_amount_limit(g.workspace_api_key, doc.currency, row.amount)
    row.request_hash, row.body_hash = token, digest
    if model is CreditNote:
        doc.credited += row.amount
        allocate_cash(doc, doc.received)
        if doc.balance == ZERO:
            stop_followup(doc)
    else:
        doc.refunded += row.amount
        allocate_cash(doc, doc.received - row.amount)
    db.session.flush()
    row.version = doc.version
    db.session.add(row)
    db.session.flush()
    value = _money(doc, row.amount)
    if model is CreditNote:
        audit("credit_note_issued", invoice=doc, details=dict(
            credit_id=row.id, number=row.number, amount=value, tax=_money(doc, row.tax),
            detail=f"{row.number} · {doc.currency} {value} · {row.reason}"))
    else:
        audit("refund_recorded", invoice=doc, details=dict(
            refund_id=row.id, amount=value, detail=f"{doc.currency} {value} · {row.method} · {row.reference}"))
    response = _entry(doc, row)
    db.session.commit()
    return jsonify(response), 201


@bp.post("/invoices/<int:invoice_id>/credit-notes")
def issue(invoice_id):
    return _record(invoice_id, CreditNote)


@bp.post("/invoices/<int:invoice_id>/refunds")
def refund(invoice_id):
    return _record(invoice_id, Refund)


def credit_pdf(invoice, row):
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher
    from .rendering import print_fonts

    if invoice.id != row.invoice_id or invoice.organization_id != row.organization_id:
        abort(404)
    language = invoice.options["language"]
    markup = render_template("documents/credit_note.html", styles=print_fonts(), doc=invoice, note=row,
                             lang=language, t=partial(translate, language),
                             day=partial(format_date, pattern=invoice.options.get("date_format", "DD.MM.YYYY")),
                             money=partial(format_decimal, language=language, currency=invoice.currency))
    return HTML(string=markup, url_fetcher=URLFetcher(allowed_protocols={"data"}, allow_redirects=False,
                                                     fail_on_errors=True)).write_pdf()


@bp.get("/credit-notes/<int:credit_id>/pdf")
@limiter.limit("30 per minute")
def pdf(credit_id):
    from .rendering import _download

    note = scoped(CreditNote).filter_by(id=credit_id).first_or_404()
    return _download(credit_pdf(_invoice(note.invoice_id), note), note.number)
