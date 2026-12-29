"""Expense schedules and explicit receipt bookings. Payroll stays in the payroll ledger."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import re

from flask import Blueprint, abort, g, jsonify, render_template, request, session
from flask_login import current_user, login_required
from sqlalchemy import CheckConstraint, Index, and_, or_

from .access import audit, can_access, limited, org_id, require_module, require_write, scoped
from .extensions import db, limiter
from .finance import PRECISIONS, money, number
from .i18n import business_today, request_language, translate
from .models import ExactDecimal, Receipt, TenantRecord
from .receipt_reader import CATEGORIES
from .services import get_profile
from .validation import choice, integer, iso_date, object_data, text

bp = Blueprint("expenses", __name__)
MONTHS = {"once": 0, "monthly": 1, "quarterly": 3, "yearly": 12}
COSTS = {
    **CATEGORIES,
    "premises": ("Rent & premises", "Miete & Räume", "Loyer et locaux", "Affitto e locali"),
    "insurance": ("Insurance", "Versicherungen", "Assurances", "Assicurazioni"),
    "marketing": ("Marketing", "Marketing", "Marketing", "Marketing"),
    "bank": ("Bank fees", "Bankgebühren", "Frais bancaires", "Spese bancarie"),
    "utilities": ("Utilities", "Nebenkosten", "Charges", "Utenze"),
}


class Expense(TenantRecord, db.Model):
    __tablename__ = "expenses"
    label = db.Column(db.String(160), nullable=False)
    supplier = db.Column(db.String(160), nullable=False, default="")
    category = db.Column(db.String(32), nullable=False, default="other")
    amount = db.Column(ExactDecimal(3), nullable=False)
    vat = db.Column(ExactDecimal(3))
    currency = db.Column(db.String(3), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date)
    frequency = db.Column(db.String(12), nullable=False, default="once")
    anchor_day = db.Column(db.Integer, nullable=False)
    receipt_id = db.Column(db.ForeignKey("receipts.id", ondelete="SET NULL"), unique=True)
    note = db.Column(db.String(1000), nullable=False, default="")
    voided = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        CheckConstraint("amount > 0 AND (vat IS NULL OR (vat >= 0 AND vat <= amount))", name="valid_amount"),
        Index(None, "organization_id", "start_date", "end_date"),
    )


@dataclass(frozen=True)
class ExpenseRow:
    id: int
    day: date
    label: str
    supplier: str
    category: str
    amount: Decimal
    vat: Decimal | None
    currency: str
    frequency: str
    receipt_id: int | None


def category_label(code, language):
    return translate(language, *COSTS.get(code, COSTS["other"]))


def _tr(*words):
    return translate(request.headers.get("X-UI-Language") or request_language(), *words)


@bp.before_request
@login_required
def authorize():
    require_module("expenses")
    if request.method not in {"GET", "HEAD"}:
        from .receipts import _lock_writer

        _lock_writer("expenses")


def _dates(row, start, end):
    """Jump directly to the report period. Keep day 31 after a shorter month."""
    first = row.start_date
    until = min(end, row.end_date or end)
    if first > until or until < start:
        return
    interval = MONTHS[row.frequency]
    if not interval:
        if first >= start:
            yield first
        return
    offset = max(0, (start.year - first.year) * 12 + start.month - first.month)
    offset += -offset % interval
    limit = (until.year - first.year) * 12 + until.month - first.month
    for step in range(offset, limit + 1, interval):
        y, m = divmod(first.month - 1 + step, 12)
        year, month = first.year + y, m + 1
        day = date(year, month, min(row.anchor_day, monthrange(year, month)[1]))
        if max(start, first) <= day <= until:
            yield day


def _receipt_scope():
    """Staff see their own uploads. An Expenses grant covers only uploads made here."""
    scope = [Receipt.organization_id == org_id()]
    if limited():
        scope.append(Receipt.uploaded_by == current_user.id)
    if not can_access("receipts"):
        scope.append(Receipt.via_expense.is_(True))
    return scope


def _records(start, end, currency=None, *, include_receipts=True):
    require_module("expenses")
    if start > end or (end - start).days >= 3660:
        raise ValueError("Choose a period of up to ten years.")
    query = scoped(Expense).filter(
        Expense.voided.is_(False), Expense.start_date <= end,
        or_(Expense.end_date.is_(None), Expense.end_date >= start),
        or_(Expense.frequency != "once", Expense.start_date >= start),
    ).yield_per(500)
    if currency and currency != "all":
        query = query.filter_by(currency=choice(currency, PRECISIONS, "currency"))
    if not include_receipts or ("integration_key_id" in g and g.get("integration_scope") != "workspace"):
        return ((row, None) for row in query)
    return query.outerjoin(Receipt, and_(Expense.receipt_id == Receipt.id, *_receipt_scope())).add_columns(Receipt.id)


def expense_rows(start, end, currency=None):
    """Expand each booking once, including only explicitly recorded receipts."""
    entries = []
    for row, receipt_id in _records(start, end, currency):
        for day in _dates(row, start, end):
            if len(entries) >= 50_000:
                raise ValueError("Choose a shorter expense period.")
            entries.append(ExpenseRow(row.id, day, row.label, row.supplier, row.category,
                                      row.amount, row.vat, row.currency, row.frequency, receipt_id))
    return sorted(entries, key=lambda entry: (entry.day, entry.id))


def _period(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d{3}-(0[1-9]|1[0-2])", value):
        raise ValueError("Choose a valid month.")
    first = date.fromisoformat(value + "-01")
    return first, first.replace(day=monthrange(first.year, first.month)[1])


def _detail(row, day, receipt_id=None):
    return {
        "id": row.id, "version": row.version, "day": day.isoformat(), "label": row.label,
        "supplier": row.supplier, "category": row.category, "amount": number(row.amount),
        "vat": number(row.vat) if row.vat is not None else "", "currency": row.currency,
        "start_date": row.start_date.isoformat(),
        "end_date": row.end_date.isoformat() if row.end_date else "",
        "frequency": row.frequency, "receipt_id": receipt_id, "note": row.note,
    }


@bp.get("/expenses")
def expenses():
    lang = get_profile()["language"]
    prefill = None
    if "receipt" in request.args:
        require_write()
        # Recheck availability and the exact revision reviewed in Receipts.
        row = _available_receipts().filter_by(
            id=integer(request.args["receipt"], "receipt", 1),
            version=integer(request.args.get("version"), "version", 1),
        ).first()
        if row:
            prefill = _receipt_choice(row)
    return render_template("expenses.html", categories={key: category_label(key, lang) for key in COSTS},
                           today=business_today().isoformat(), prefill=prefill)


@bp.get("/api/expenses")
def listing():
    month = request.args.get("month", business_today().isoformat()[:7])
    currency = request.args["currency"] if "currency" in request.args else get_profile()["currency"]
    return jsonify(monthly_expenses(month, currency, include_payroll=True, include_receipts=True))


def monthly_expenses(month, currency, *, include_payroll=False, include_receipts=False):
    """API keys receive expense entries only, excluding confidential payroll and receipt links."""
    start, end = _period(month)
    code = choice(currency, PRECISIONS, "currency")
    rows = []
    total = Decimal(0)
    for row, receipt_id in _records(start, end, code, include_receipts=include_receipts):
        for day in _dates(row, start, end):
            detail = _detail(row, day, receipt_id)
            if include_receipts:
                detail["has_receipt"] = row.receipt_id is not None
            rows.append(detail)
            total += row.amount
    rows.sort(key=lambda row: (row["day"], row["id"]), reverse=True)
    result = {"rows": rows, "start": start.isoformat(), "end": end.isoformat(), "currency": code,
              "total": number(total)}
    if include_payroll and code == "CHF" and can_access("payroll"):
        from .payroll import payroll_costs

        payroll = sum(payroll_costs(start, end, code).values(), Decimal(0))
        result.update(payroll=number(payroll), total=number(total + payroll))
    return result


@bp.get("/api/expenses/schedules")
def schedules():
    start, _ = _period(request.args.get("month", business_today().isoformat()[:7]))
    code = choice(request.args.get("currency"), PRECISIONS, "currency")
    rows = scoped(Expense).filter_by(voided=False, currency=code).filter(
        Expense.frequency != "once", or_(Expense.end_date.is_(None), Expense.end_date >= start))
    upcoming = []
    for row in rows:
        day = next(_dates(row, start, date.max), None)
        if day:
            upcoming.append(_detail(row, day))
    return jsonify(sorted(upcoming, key=lambda r: (r["day"], r["id"])))


def receipt_linked(receipt_id=Receipt.id):
    return scoped(Expense).filter(Expense.receipt_id == receipt_id).exists()


def _available_receipts():
    return Receipt.query.filter(*_receipt_scope(), Receipt.archived.is_(False), ~receipt_linked())


@bp.get("/api/expenses/receipts")
def receipt_choices():
    """Show the caller's available, unbooked receipts in this workspace."""
    require_write()
    rows = _available_receipts()
    q = request.args.get("q", "").strip()[:120]
    if q:
        rows = rows.filter(or_(Receipt.merchant.icontains(q, autoescape=True),
                               Receipt.filename.icontains(q, autoescape=True)))
    page = integer(request.args.get("page", 1), "page", 1)
    records = rows.order_by(Receipt.id.desc()).limit(26).offset(25 * (page - 1)).all()
    return jsonify(more=len(records) > 25, rows=[_receipt_choice(r) for r in records[:25]])


def _can_file(row):
    return row.via_expense and row.version == 1 and row.uploaded_by == current_user.id


def _receipt_choice(r):
    return {
        "id": r.id, "version": r.version, "supplier": r.merchant[:160], "filename": r.filename,
        "category": r.category, "start_date": r.day.isoformat() if r.day else "", "period": r.period,
        "amount": number(r.amount) if r.amount is not None else "", "currency": r.currency,
        "vat": number(r.vat) if r.vat is not None else "",
        "can_file": _can_file(r),
    }


@bp.post("/api/expenses/receipt-upload")
@limiter.limit("60 per minute")
def receipt_upload():
    from .receipts import store_upload

    if session.get("demo_token"):
        abort(403)
    row, duplicate, _ = store_upload(request.files.get("file"), via_expense=True)
    if duplicate:
        if not _available_receipts().filter_by(id=row.id).first():
            abort(409, _tr("This file is already in Receipts and cannot be linked here.",
                           "Diese Datei ist bereits unter Belege gespeichert und hier nicht verfügbar.",
                           "Ce fichier est déjà enregistré dans les justificatifs et ne peut pas être lié ici.",
                           "Questo file è già salvato tra i giustificativi e non può essere collegato qui."))
    return jsonify(receipt=_receipt_choice(row), duplicate=duplicate), 200 if duplicate else 201


@bp.get("/expenses/receipts/<int:row_id>/original")
def original(row_id):
    from .receipts import download_original

    return download_original(Receipt.query.filter(*_receipt_scope(), Receipt.id == row_id).first_or_404())


def _attach(data):
    receipt_id = integer(data["receipt_id"], "receipt", 1)
    row = Receipt.query.filter(*_receipt_scope(), Receipt.id == receipt_id).with_for_update().first_or_404()
    if (row.archived or integer(data.get("receipt_version"), "version", 1) != row.version
            or scoped(Expense).filter_by(receipt_id=row.id).first()):
        abort(409, _tr("This receipt changed or is already recorded. Select it again.",
                       "Dieser Beleg wurde geändert oder bereits erfasst. Wähle ihn erneut.",
                       "Ce justificatif a changé ou a déjà été enregistré. Sélectionnez-le à nouveau.",
                       "Questo giustificativo è cambiato o è già registrato. Selezionalo di nuovo."))
    return row


def _amount(raw, code):
    if isinstance(raw, str):
        raw = raw.strip().replace(",", ".")
        if re.fullmatch(r"[0-9]{1,3}(['’ \u00a0\u202f])[0-9]{3}(?:\1[0-9]{3})*(?:\.[0-9]+)?", raw):
            raw = re.sub(r"['’ \u00a0\u202f]", "", raw)
    return money(raw, code)


def _fields(data, previous=None, day=None):
    label = text(data.get("label"), "label", required=True)
    if not label.isprintable():
        raise ValueError("Use a single line for the expense name.")
    currency = choice(data["currency"] if "currency" in data else get_profile()["currency"], PRECISIONS, "currency")
    amount = _amount(data.get("amount"), currency)
    vat = _amount(data["vat"], currency) if data.get("vat") not in (None, "") else None
    if amount <= 0 or vat is not None and vat > amount:
        raise ValueError(_tr("Enter a positive total. VAT cannot exceed the total.",
                             "Der Betrag muss positiv sein. Die MWST darf ihn nicht übersteigen.",
                             "Le total doit être positif. La TVA ne peut pas le dépasser.",
                             "Il totale deve essere positivo. L’IVA non può superarlo."))
    frequency = choice(data.get("frequency", "once"), MONTHS, "frequency")
    start = iso_date(data.get("start_date"), "expense")
    end = iso_date(data["end_date"], "end") if data.get("end_date") not in (None, "") else None
    if start.year < 1000 or end and (end < start or frequency == "once"):
        raise ValueError(_tr("Check the first and last expense dates.", "Prüfe das Start- und Enddatum.",
                             "Vérifiez les dates de début et de fin.", "Controlla le date di inizio e fine."))
    anchor_day = start.day
    if previous and previous.frequency != "once":
        if start != day:
            raise ValueError("Start a new schedule to change the billing day.")
        anchor_day = previous.anchor_day
    linked = previous.receipt_id if previous else None
    receipt = None
    if data.get("receipt_id") is not None:
        if previous and (linked is not None or previous.frequency != "once"):
            abort(409)
        receipt = _attach(data)
        linked = receipt.id
    if linked is not None and frequency != "once":
        raise ValueError(_tr("A receipt can be recorded only once.", "Ein Beleg kann nur einmal erfasst werden.",
                             "Un justificatif ne peut être enregistré qu’une seule fois.",
                             "Un giustificativo può essere registrato una sola volta."))
    supplier = text(data.get("supplier"), "supplier")
    category = choice(data.get("category", "other"), COSTS, "category")
    if data.get("file_receipt") is True:
        # Only the original uploader may file their own newly scanned expense receipt.
        # Never overwrite a previously edited filing or another employee's scan.
        if receipt is None or not _can_file(receipt):
            abort(409)
        receipt.day, receipt.period = start, start.isoformat()[:7]
        receipt.amount, receipt.vat, receipt.currency = amount, vat, currency
        receipt.merchant = supplier
        receipt.category = category if category in CATEGORIES else "other"
        receipt.source = "manual"
        audit("receipt_updated", details={"receipt": linked})
    return dict(label=label, supplier=supplier, category=category, currency=currency, amount=amount, vat=vat,
                start_date=start, end_date=end, frequency=frequency, anchor_day=anchor_day,
                receipt_id=linked, note=text(data.get("note"), "note", maximum=1000))


@bp.post("/api/expenses")
def create():
    detail = create_expense(request.get_json(), allow_receipt=True)
    db.session.commit()
    return jsonify(detail), 201


def create_expense(data, *, allow_receipt=False):
    """The caller commits the expense and its audit record in the same transaction."""
    require_module("expenses")
    require_write()
    data = object_data(data)
    if not allow_receipt and data.keys() - {
        "label", "supplier", "category", "amount", "currency", "vat", "frequency", "start_date", "end_date", "note",
    }:
        raise ValueError("Unexpected expense field.")
    row = Expense(organization_id=org_id(), **_fields(data))
    db.session.add(row)
    db.session.flush()
    audit("expense_added", details={"expense": row.id})
    return _detail(row, row.start_date, row.receipt_id)


def _book_occurrence(row, day, data):
    """Turn a single recurrence into a one-off booking and resume the original rule."""
    if (data.get("receipt_for_day") is not True or data.get("frequency") != row.frequency
            or data.get("start_date") != day.isoformat()
            or (data.get("end_date") or "") != (row.end_date.isoformat() if row.end_date else "")):
        raise ValueError(_tr("Attach the receipt to one date without changing the schedule.",
                             "Verknüpfe den Beleg mit einem Termin, ohne die Wiederholung zu ändern.",
                             "Liez le justificatif à une date sans modifier la récurrence.",
                             "Collega il giustificativo a una data senza modificare la ricorrenza."))
    values = _fields({**data, "frequency": "once", "end_date": ""})
    if day < date.max:
        following = next(_dates(row, day + timedelta(days=1), date.max), None)
        if following:
            # Retain the original day (e.g. the 31st) even if the next due date is in February.
            db.session.add(Expense(
                organization_id=org_id(), start_date=following, end_date=row.end_date,
                anchor_day=row.anchor_day, frequency=row.frequency, note=row.note,
                label=row.label, supplier=row.supplier, category=row.category,
                amount=row.amount, currency=row.currency, vat=row.vat,
            ))
    return values


@bp.route("/api/expenses/<int:row_id>", methods=["PUT", "DELETE"])
def change(row_id):
    row = scoped(Expense).filter_by(id=row_id, voided=False).with_for_update().first_or_404()
    data = object_data(request.get_json())
    if row.version != integer(data.get("version"), "version", 1):
        abort(409, _tr("This expense changed. Reload to continue.", "Die Ausgabe wurde geändert. Lade die Seite neu.",
                       "Cette dépense a changé. Rechargez la page.", "La spesa è cambiata. Ricarica la pagina."))
    day = iso_date(data.get("day"), "expense")
    if not any(_dates(row, day, day)):
        abort(409)
    remove = request.method == "DELETE"
    if remove:
        values = {}
    elif row.frequency != "once" and data.get("receipt_id") is not None:
        values = _book_occurrence(row, day, data)
    else:
        values = _fields(data, row, day)
    previous_id = row.id
    if row.start_date < day:
        # Split the rule rather than changing previously incurred occurrences.
        row.end_date = day - timedelta(days=1)
        if not remove:
            row = Expense(organization_id=org_id(), **values)
            db.session.add(row)
    elif remove:
        row.voided, row.receipt_id = True, None
    else:
        for key, value in values.items():
            setattr(row, key, value)
    db.session.flush()
    audit("expense_stopped" if remove else "expense_updated",
          details={"expense": row.id, "previous": previous_id, "day": day.isoformat()})
    result = {"removed": True} if remove else _detail(row, row.start_date, values.get("receipt_id")
                                                       if data.get("receipt_id") is not None else None)
    db.session.commit()
    return jsonify(result)
