"""Swiss monthly payroll and reusable standalone employee statements."""
from calendar import monthrange
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import re
from zipfile import ZipFile, ZIP_STORED

from flask import Blueprint, abort, current_app, jsonify, render_template, request, send_file
from flask_login import login_required
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import CheckConstraint, Index, UniqueConstraint, func

from .access import audit, can_access, membership, org_id, owned, scoped
from .extensions import db, limiter
from .finance import decimal, number
from .i18n import LANGUAGES, business_today, request_language, translate
from .lifecycle import message_file
from .models import AuditEvent, BusinessProfile, ExactDecimal, TenantRecord, utcnow
from .salary import (ADJUSTMENTS, LABELS, PAY_TYPES, RECURRING, STANDARD, amount,
                     calculate, chf, deduction_rules, default_rules, hours, recurring_pay)
from .services import as_utc
from .validation import choice, email, integer, iso_date, object_data, text

bp = Blueprint("payroll", __name__)


class Employee(TenantRecord, db.Model):
    __tablename__ = "employees"
    number = db.Column(db.String(32))
    details = db.Column(db.JSON, nullable=False)
    archived = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (UniqueConstraint("organization_id", "number"),)


class GeneratedPayslip(TenantRecord, db.Model):
    """Immutable PDF inputs. These standalone copies never appear in expense totals."""
    __tablename__ = "generated_payslips"
    employee_id = db.Column(db.ForeignKey("employees.id"), nullable=False)
    created_by = db.Column(db.ForeignKey("users.id"), nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    snapshot = db.Column(db.JSON, nullable=False)
    fingerprint = db.Column(db.String(64), nullable=False)
    __table_args__ = (UniqueConstraint("organization_id", "fingerprint"),)


class Payslip(TenantRecord, db.Model):
    __tablename__ = "payslips"
    employee_id = db.Column(db.ForeignKey("employees.id"), nullable=False)
    created_by = db.Column(db.ForeignKey("users.id"), nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    revision = db.Column(db.Integer, nullable=False)
    snapshot = db.Column(db.JSON, nullable=False)
    cost = db.Column(ExactDecimal(2), nullable=False)
    voided_at = db.Column(db.DateTime(timezone=True))
    voided_by = db.Column(db.ForeignKey("users.id"))
    reason = db.Column(db.String(300), nullable=False, default="")
    __table_args__ = (
        UniqueConstraint("organization_id", "employee_id", "period_end", "revision"),
        Index("uq_payslip_active", "organization_id", "employee_id", "period_end", unique=True,
              sqlite_where=voided_at.is_(None), postgresql_where=voided_at.is_(None)),
        Index(None, "organization_id", "period_end"),
        CheckConstraint("cost >= 0 AND revision > 0", name="valid_cost"),
    )


class PayslipDelivery(TenantRecord, db.Model):
    """Delivery evidence belongs with the private payroll records."""
    __tablename__ = "payslip_deliveries"
    payslip_id = db.Column(db.ForeignKey("payslips.id"), index=True)
    generated_id = db.Column(db.ForeignKey("generated_payslips.id"), index=True)
    sender = db.Column(db.String(254), nullable=False)
    status = db.Column(db.String(16), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    last_id = db.Column(db.Integer, nullable=False)
    __table_args__ = (
        UniqueConstraint("organization_id", "request_hash"),
        CheckConstraint("(payslip_id IS NULL) <> (generated_id IS NULL)", name="one_slip"),
    )


def payroll_costs(start, end, currency):
    """One month-end payroll cost. No employee fields leave this module."""
    if not can_access("payroll") or currency != "CHF":
        return {}
    rows = scoped(Payslip).filter(Payslip.voided_at.is_(None), Payslip.period_end.between(start, end))
    return dict(rows.with_entities(Payslip.period_end, func.sum(Payslip.cost)).group_by(Payslip.period_end).all())


@bp.before_request
@login_required
def authorize():
    from .access import require_payroll
    require_payroll()


def _tr(*labels):
    return translate(request.headers.get("X-UI-Language") or request_language(), *labels)


def _profile(*, lock=True):
    query = scoped(BusinessProfile)
    if lock and request.method != "GET":
        query = query.with_for_update()
    profile = query.one().details
    if profile.get("country") != "CH":
        abort(403, _tr("Swiss payroll requires a Swiss company.", "Die Lohnabrechnung erfordert eine Schweizer Firma.",
                       "La paie suisse exige une entreprise suisse.", "Serve un’azienda svizzera."))
    return profile


def _payload(allowed):
    data = object_data(request.get_json())
    if data.keys() - allowed:
        abort(422, "Unexpected field.")
    return data


def _month(value):
    if not isinstance(value, str) or not re.fullmatch(r"202[67]-(0[1-9]|1[0-2])", value):
        abort(422, _tr("Choose a month in 2026 or 2027.", "Wähle einen Monat in 2026 oder 2027.",
                       "Choisissez un mois en 2026 ou 2027.", "Scegli un mese del 2026 o 2027."))
    first = date.fromisoformat(value + "-01")
    return first.replace(day=monthrange(first.year, first.month)[1])


def _line(value, field, limit, required=False):
    return " ".join(text(value, field, maximum=limit, required=required).split())


def _ahv_number(raw):
    """Swiss 756 prefix and EAN-13 checksum. Never echo an identifier in errors."""
    value = text(raw, "AHV number", maximum=24)
    if not value:
        return ""
    if re.fullmatch(r"756([. ]?)[0-9]{4}\1[0-9]{4}\1[0-9]{2}", value):
        digits = value.replace(".", "").replace(" ", "")
        if sum(int(digit) * (3 if i % 2 else 1) for i, digit in enumerate(digits)) % 10 == 0:
            return f"756.{digits[3:7]}.{digits[7:11]}.{digits[11:]}"
    abort(422, _tr("Check the 13-digit OASI number beginning with 756.",
                   "Prüfe die AHV-Nummer. Sie muss mit 756 beginnen und 13 Stellen haben.",
                   "Vérifiez le numéro AVS à 13 chiffres commençant par 756.",
                   "Verifica il numero AVS di 13 cifre che inizia per 756."))


def _employee(record):
    return {"pay_type": "monthly", "hours": "0", "hourly_rate": "0.00",
            "ahv_number": "", **RECURRING,
            **record.details, "deductions": default_rules(record.details),
            "id": record.id, "number": record.number or "",
            "archived": record.archived, "version": record.version}


def _summary(slip):
    person = slip.snapshot["employee"]
    return {"id": slip.id, "employee_id": slip.employee_id, "name": person["name"],
            "email": person["email"], "number": person["number"], "month": slip.period_end.isoformat()[:7],
            "revision": slip.revision, "voided": bool(slip.voided_at), "reason": slip.reason,
            "created_at": as_utc(slip.created_at),
            **{k: slip.snapshot["pay"][k] for k in ("gross", "net", "payout", "cost")}}


@bp.get("/payroll")
def payroll():
    from flask import g
    from .delivery import Mailbox

    profile = _profile()
    selected = request.args.get("month")
    day = _month(selected) if selected else business_today()
    rules = {k: translate(profile["language"], *LABELS[k]) for k in STANDARD}
    connected = not g.get("public_demo") and membership().role == "owner" and scoped(Mailbox).first() is not None
    return render_template("payroll.html", month=day.isoformat()[:7], rules=rules, payroll_email=connected,
                           initial_rules=default_rules({}), company=profile["name"])


@bp.get("/api/payroll")
def overview():
    _profile()
    end = _month(request.args.get("month", business_today().isoformat()[:7]))
    people = [_employee(r) for r in scoped(Employee).order_by(Employee.id)]
    slips = scoped(Payslip).filter_by(period_end=end).order_by(Payslip.id.desc())
    return jsonify(employees=sorted(people, key=lambda p: (p["archived"], p["name"].casefold())),
                   payslips=[_summary(s) for s in slips])


_MONEY = {"salary", "pension", "withholding", "employer_pension", "hourly_rate"}
_RATES = {"accident_rate", "sickness_rate", "employer_rate"}


@bp.post("/api/payroll/employees")
@bp.put("/api/payroll/employees/<int:employee_id>")
def employee(employee_id=None):
    profile = _profile()
    data = _payload(_MONEY | _RATES | {*RECURRING, "id", "version", "archived", "number", "name", "email",
                                      "address", "job", "language", "start_date", "end_date",
                                      "pay_type", "hours", "deductions", "ahv_number"})
    if employee_id is None:
        person = Employee(organization_id=org_id(), archived=False, details={})
        db.session.add(person)
    else:
        person = scoped(Employee).filter_by(id=employee_id).with_for_update().first_or_404()
        if integer(data.get("version"), "version", 1) != person.version:
            abort(409, _tr("Reload the employee record.", "Lade die Personaldaten neu.",
                           "Rechargez la fiche du personnel.", "Ricarica i dati del dipendente."))
    archived = data.get("archived", person.archived)
    if not isinstance(archived, bool):
        abort(422)
    fields = {**person.details, "number": person.number, **data}
    details = {
        **recurring_pay({}, fields),
        "ahv_number": _ahv_number(fields.get("ahv_number")),
        "name": _line(fields.get("name"), "name", 120, True),
        "job": _line(fields.get("job"), "job", 100),
        "address": text(fields.get("address"), "address", maximum=240),
        "email": email(fields["email"]) if fields.get("email") else "",
        "language": choice(fields.get("language") or profile.get("language", "de"), LANGUAGES, "language"),
    }
    for key in ("start_date", "end_date"):
        details[key] = iso_date(fields[key], key.removesuffix("_date")).isoformat() if fields.get(key) else ""
    if details["end_date"] and details["start_date"] > details["end_date"]:
        abort(422, _tr("Check the employment dates.", "Prüfe Ein- und Austrittsdatum.",
                       "Vérifiez les dates du contrat.", "Verifica le date del contratto."))
    for key in _MONEY:
        details[key] = chf(amount(fields.get(key)))
    details["pay_type"] = choice(fields.get("pay_type", "monthly"), PAY_TYPES, "pay type")
    details["hours"] = number(hours(fields.get("hours")))
    if "deductions" in fields:
        details["deductions"] = deduction_rules(fields["deductions"])
    if details["pay_type"] == "hourly" and not Decimal(details["hourly_rate"]):
        abort(422, _tr("Enter the hourly rate.", "Gib einen Stundenlohn ein.",
                       "Indiquez le taux horaire.", "Inserisci la tariffa oraria."))
    if details["pay_type"] == "monthly" and not Decimal(details["salary"]):
        abort(422, _tr("Enter a monthly salary.", "Gib einen Monatslohn ein.",
                       "Indiquez un salaire mensuel.", "Inserisci uno stipendio mensile."))
    for key in _RATES:
        details[key] = number(decimal(fields.get(key), scale=3, maximum="100", label="Rate"))
    person.number = _line(fields.get("number"), "number", 32) or None
    person.details, person.archived = details, archived
    db.session.flush()
    audit("employee_saved", details={"employee_id": person.id, "archived": archived})
    response = _employee(person)
    db.session.commit()
    return jsonify(response), 200 if employee_id else 201


def _can_delete(slip):
    member = membership()
    if isinstance(slip, GeneratedPayslip):
        return member.role == "owner" or member.user_id == slip.created_by
    return member.role == "owner" and slip.voided_at is not None


@bp.get("/api/payroll/employees/<int:employee_id>/history")
def history(employee_id):
    owned(Employee, employee_id)
    slips = scoped(Payslip).filter_by(employee_id=employee_id)
    rows = [dict(_summary(s), generated=False, can_delete=_can_delete(s)) for s in slips]
    for s in scoped(GeneratedPayslip).filter_by(employee_id=employee_id):
        p = s.snapshot["employee"]
        rows.append({"id": s.id, "employee_id": employee_id, "name": p["name"], "email": p["email"],
                     "generated": True, "can_delete": _can_delete(s),
                     "month": s.period_end.isoformat()[:7], "created_at": as_utc(s.created_at),
                     **{k: s.snapshot["pay"][k] for k in ("gross", "net", "payout", "start", "end")}})
    return jsonify(sorted(rows, key=lambda r: (r["month"], r["created_at"], r["id"]), reverse=True))


@bp.delete("/api/payroll/employees/<int:employee_id>/history")
@limiter.limit("30 per minute")
def delete_slip(employee_id):
    """Delete exactly the reviewed copies, never the active payroll expense."""
    entries = _payload({"slips"}).get("slips")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 500:
        abort(422, "Select between 1 and 500 payslips.")
    selected = {True: {}, False: {}}
    for entry in entries:
        if (object_data(entry).keys() != {"id", "generated", "created_at"}
                or type(entry["generated"]) is not bool or not isinstance(entry["created_at"], str)):
            abort(422, "Select payslips from this employee’s history.")
        group = selected[entry["generated"]]
        key = integer(entry["id"], "id", 1)
        if key in group:
            abort(422, "Duplicate payslip.")
        group[key] = entry["created_at"]

    # Keep the same lock order as payroll generation, delivery and voiding.
    _profile()
    owned(Employee, employee_id)
    for generated, ids in selected.items():
        if not ids:
            continue
        model = GeneratedPayslip if generated else Payslip
        copies = (scoped(model).filter_by(employee_id=employee_id).filter(model.id.in_(ids))
                  .order_by(model.id).with_for_update().all())
        if len(copies) != len(ids):
            abort(404)
        for slip in copies:
            if not generated and not slip.voided_at:
                abort(409, _tr("Void this payslip before deleting it.", "Storniere die Abrechnung vor dem Löschen.",
                               "Annulez la fiche avant de la supprimer.", "Annulla la busta paga prima di eliminarla."))
            if not _can_delete(slip):
                abort(403)
            if as_utc(slip.created_at) != ids[slip.id]:
                abort(409, _tr("Reload the payslip history.", "Lade den Verlauf neu.",
                               "Rechargez l’historique.", "Ricarica lo storico."))
        field = "generated_id" if generated else "payslip_id"
        scoped(PayslipDelivery).filter(getattr(PayslipDelivery, field).in_(ids)).delete(synchronize_session=False)
        for slip in copies:
            details = {field: slip.id}
            if not generated:
                # Preserve version numbering without retaining the pay, note or PDF.
                details.update(employee_id=employee_id, month=slip.period_end.isoformat()[:7], revision=slip.revision)
            audit("payslip_deleted", details=details)
            db.session.delete(slip)
    db.session.commit()
    return "", 204


def _keep_pdf_ids_unique(saved, field):
    """SQLite may recycle deleted IDs. Never let a stale PDF link open a different slip."""
    if db.engine.dialect.name != "sqlite":
        return
    last_deleted = (scoped(AuditEvent).filter_by(action="payslip_deleted")
                    .with_entities(func.max(AuditEvent.details[field].as_integer())).scalar())
    if last_deleted and any(row.id <= last_deleted for row in saved):
        last_id = max(last_deleted, *(row.id for row in saved))
        for i, row in enumerate(saved, 1):
            row.id = last_id + i
        db.session.flush()


def _company(profile):
    return {k: profile.get(k, "") for k in ("name", "address", "postal_code", "city", "logo")}


def _statement(data, *, lock=False):
    """Calculate only. A PDF never mutates the booked payroll ledger."""
    allowed = {"employee_id", "version", "start", "end", "pay_type", "salary", "hourly_rate",
               "hours", "deductions", "bonus", "note", *RECURRING}
    if object_data(data).keys() - allowed:
        abort(422, "Unexpected payslip field.")
    profile = _profile(lock=lock)
    employee_id = integer(data.get("employee_id"), "employee", 1)
    person = _employee(owned(Employee, employee_id))
    if "version" in data and integer(data["version"], "version", 1) != person["version"]:
        _conflict()
    start, end = (iso_date(data.get(key), key) for key in ("start", "end"))
    if end < start or start.year < 1000:
        abort(422, _tr("Check the pay period.", "Prüfe den Abrechnungszeitraum.",
                       "Vérifiez la période de paie.", "Verifica il periodo di paga."))
    # Only full supported payroll months can use year-to-date insurance bases.
    # Any free-form period is an explicit calculation from the supplied rates.
    active = (not person["archived"] and person["start_date"] <= end.isoformat()
              and (not person["end_date"] or person["end_date"] >= start.isoformat()))
    regular = (active and end.year in (2026, 2027) and start == end.replace(day=1)
               and end.day == monthrange(end.year, end.month)[1])
    prior = []
    bookable = False
    if regular:
        year = scoped(Payslip).filter_by(employee_id=employee_id, voided_at=None).filter(
            Payslip.period_end.between(date(end.year, 1, 1), date(end.year, 12, 31)))
        bookable = True
        for slip in year.order_by(Payslip.period_end):
            if slip.period_end >= end:
                bookable = False
                break
            prior.append(slip.snapshot["pay"]["basis"])
    pay = calculate(person, end, data, prior, profile["language"], manual_period=not regular)
    pay.update(start=start.isoformat(), end=end.isoformat())
    source = {**recurring_pay(person, data), "pay_type": data.get("pay_type", person["pay_type"]),
              "deductions": deduction_rules(data.get("deductions", person["deductions"])),
              "start": pay["start"], "end": pay["end"], "note": pay["note"], "bonus": chf(amount(data.get("bonus")))}
    if source["pay_type"] == "hourly":
        source.update(hours=pay["earnings"][0]["hours"], hourly_rate=pay["earnings"][0]["hourly_rate"])
    else:
        source["salary"] = chf(amount(data.get("salary") if data.get("salary") not in (None, "") else person["salary"]))
    # Keep unchanged legacy documents byte-comparable for history deduplication.
    for fields in (person, source):
        if not fields["additions"]:
            fields.pop("additions")
    if not any(item["kind"] == "expense" for item in source.get("additions", [])):
        pay.pop("expenses", None)
    row = GeneratedPayslip(organization_id=org_id(), employee_id=employee_id, period_end=end,
                           created_by=membership().user_id, snapshot={
                               "employee": person, "company": _company(profile), "pay": pay, "inputs": source,
                           })
    return row, regular, bookable


@bp.post("/api/payroll/calculate")
@limiter.limit("180 per minute")
def calculate_document():
    row, regular, bookable = _statement(request.get_json())
    pay = row.snapshot["pay"]
    return jsonify(**{key: pay[key] for key in ("earnings", "deductions", "gross", "deducted", "net",
                                               "reimbursement", "payout", "note", "start", "end")},
                   expenses=pay.get("expenses", []), regular=regular, bookable=bookable,
                   partial_month=regular and pay["basis"]["days"] != 30
                   and row.snapshot["inputs"]["pay_type"] == "monthly")


def _generated_download(row, content):
    pay = row.snapshot["pay"]
    name = f"Joju-{pay['start']}-{pay['end']}-{row.employee_id}.pdf"
    response = send_file(BytesIO(content), mimetype="application/pdf", as_attachment=True,
                         download_name=name, conditional=False)
    if row.id:
        response.headers["X-Payslip-ID"] = str(row.id)
    return response


def _statement_fingerprint(snapshot):
    # Match PDFs from before employee additions were introduced. Family allowances
    # and expenses were already present as period inputs, even when both were zero.
    employee = snapshot["employee"].copy()
    inputs = snapshot["inputs"].copy()
    if not employee.get("ahv_number"):
        employee.pop("ahv_number", None)
    for key, default in RECURRING.items():
        if employee.get(key) == default:
            del employee[key]
        if key not in {"allowances", "reimbursement"} and inputs.get(key) == default:
            del inputs[key]
    comparable = {**snapshot, "employee": employee, "inputs": inputs}
    return sha256(json.dumps(comparable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def generate_payslip(data, *, save=False):
    """API keys render a single document in memory. Browser users keep one copy per snapshot."""
    from .salary_pdf import render_slip

    row, _, _ = _statement(data, lock=save)
    if not save:
        # API credentials predate AHV collection. Keep identifiers out of their PDFs.
        row.snapshot["employee"].pop("ahv_number", None)
    content = render_slip(row)
    if save:
        row.fingerprint = _statement_fingerprint(row.snapshot)
        found = scoped(GeneratedPayslip).filter_by(fingerprint=row.fingerprint).first()
        if found:
            row = found
        else:
            db.session.add(row)
            db.session.flush()
            _keep_pdf_ids_unique([row], "generated_id")
            audit("payslip_generated", details={"generated_id": row.id})
        response = _generated_download(row, content)
        db.session.commit()
        return response
    return _generated_download(row, content)


@bp.post("/api/payroll/generate")
@limiter.limit("40 per minute")
def generate_document():
    return generate_payslip(request.get_json(), save=True)


@bp.get("/payroll/generated/<int:slip_id>.pdf")
@limiter.limit("60 per minute")
def generated_pdf(slip_id):
    from .salary_pdf import render_slip

    row = owned(GeneratedPayslip, slip_id)
    return _generated_download(row, render_slip(row))


@bp.get("/api/payroll/generated/<int:slip_id>")
def generated_inputs(slip_id):
    row = owned(GeneratedPayslip, slip_id)
    # Reusing a pre-upgrade document must never pull in newly configured additions.
    return jsonify({"employee_id": row.employee_id, **RECURRING, **row.snapshot["inputs"]})


def _conflict():
    abort(409, _tr("Payroll changed or the review expired. Review this month again.",
                   "Die Lohndaten haben sich geändert oder die Vorschau ist abgelaufen. Prüfe den Monat erneut.",
                   "Les données ont changé ou l’aperçu a expiré. Vérifiez à nouveau ce mois.",
                   "I dati sono cambiati o l’anteprima è scaduta. Ricontrolla il mese."))


def _run(confirm):
    profile = _profile()
    data = _payload({"month", "entries", "token"} if confirm else {"month", "entries"})
    end = _month(data.get("month"))
    entries = data.get("entries")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        abort(422, _tr("Choose 1 to 100 employees.", "Wähle 1 bis 100 Mitarbeitende.",
                       "Choisissez de 1 à 100 personnes.", "Scegli da 1 a 100 dipendenti."))
    assignments = {}
    for item in entries:
        if object_data(item).keys() - ADJUSTMENTS - {"employee_id", "note"}:
            abort(422, "Unexpected field.")
        key = integer(item.get("employee_id"), "employee", 1)
        if key in assignments:
            abort(422, "Duplicate employee.")
        assignments[key] = item
    people = scoped(Employee).filter(Employee.id.in_(assignments)).order_by(Employee.id).with_for_update().all()
    if len(people) != len(assignments):
        abort(404)
    previous = {key: [] for key in assignments}
    revisions = {key: 1 for key in assignments}
    deleted = scoped(AuditEvent).filter_by(action="payslip_deleted").filter(
        AuditEvent.details["month"].as_string() == data["month"],
        AuditEvent.details["employee_id"].as_integer().in_(assignments),
    ).with_entities(AuditEvent.details)
    for (details,) in deleted:
        key = details["employee_id"]
        revisions[key] = max(revisions[key], details["revision"] + 1)
    year = scoped(Payslip).filter(Payslip.employee_id.in_(assignments), Payslip.period_end.between(
        date(end.year, 1, 1), date(end.year, 12, 31)))
    for slip in year.order_by(Payslip.period_end, Payslip.revision):
        if slip.period_end == end:
            revisions[slip.employee_id] = max(revisions[slip.employee_id], slip.revision + 1)
        if slip.voided_at:
            continue
        if slip.period_end >= end:
            abort(409, _tr("This month or a later month in this year is already final. Correct the latest payslip first.",
                           "Dieser oder ein späterer Monat im selben Jahr ist abgeschlossen. Korrigiere zuerst die letzte Abrechnung.",
                           "Ce mois ou un mois ultérieur de cette année est clôturé. Corrigez d’abord la dernière fiche.",
                           "Questo mese o uno successivo dello stesso anno è chiuso. Correggi prima l’ultimo cedolino."))
        previous[slip.employee_id].append(slip.snapshot["pay"]["basis"])
    company = _company(profile)
    snapshots = []
    for person in people:
        employee_data = _employee(person)
        pay = calculate(employee_data, end, assignments[person.id], previous[person.id], profile["language"])
        snapshots.append({"employee": employee_data, "company": company,
                          "revision": revisions[person.id], "pay": pay})
    # Only a digest travels to the client. Confirmation recalculates against
    # locked records, including any earlier payroll that changes the annual cap.
    payload = [org_id(), membership().user_id, snapshots]
    digest = sha256(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="joju.salary.review",
                                    signer_kwargs={"digest_method": sha256})
    if not confirm:
        return jsonify(rows=[s["pay"] for s in snapshots], token=signer.dumps(digest))
    token = data.get("token")
    if not isinstance(token, str) or len(token) > 256:
        _conflict()
    try:
        if signer.loads(token, max_age=900) != digest:
            _conflict()
    except BadData:
        _conflict()
    saved = [Payslip(organization_id=org_id(), employee_id=s["employee"]["id"],
                     created_by=membership().user_id, period_end=end, revision=s["revision"],
                     cost=Decimal(s["pay"]["cost"]), snapshot=s) for s in snapshots]
    db.session.add_all(saved)
    db.session.flush()
    _keep_pdf_ids_unique(saved, "payslip_id")
    for row in saved:
        audit("payslip_finalized", details={"payslip_id": row.id})
    result = [_summary(row) for row in saved]
    db.session.commit()
    return jsonify(payslips=result), 201


@bp.post("/api/payroll/preview")
@limiter.limit("60 per minute")
def preview():
    return _run(False)


@bp.post("/api/payroll/confirm")
@limiter.limit("20 per minute")
def confirm():
    return _run(True)


@bp.post("/api/payroll/<int:slip_id>/void")
def void(slip_id):
    reason = text(_payload({"reason"}).get("reason"), "reason", required=True, maximum=300)
    scoped(BusinessProfile).with_for_update().one()
    row = scoped(Payslip).filter_by(id=slip_id).with_for_update().first_or_404()
    later = scoped(Payslip).filter_by(employee_id=row.employee_id, voided_at=None).filter(
        Payslip.period_end > row.period_end, Payslip.period_end <= date(row.period_end.year, 12, 31))
    if row.voided_at or later.first():
        abort(409, _tr("Void the latest payslip of the year first.", "Storniere zuerst die letzte Abrechnung des Jahres.",
                       "Annulez d’abord la dernière fiche de l’année.", "Storna prima l’ultimo cedolino dell’anno."))
    row.voided_at, row.voided_by, row.reason = utcnow(), membership().user_id, reason
    audit("payslip_voided", details={"payslip_id": row.id})
    result = _summary(row)
    db.session.commit()
    return jsonify(result)


def _filename(row):
    return f"Joju-{row.period_end:%Y-%m}-{row.employee_id}-v{row.revision}"


@bp.get("/payroll/<int:slip_id>.pdf")
@limiter.limit("60 per minute")
def pdf(slip_id):
    from .salary_pdf import render_slip

    row = owned(Payslip, slip_id)
    return send_file(BytesIO(render_slip(row)), mimetype="application/pdf", as_attachment=True,
                     download_name=_filename(row) + ".pdf", conditional=False)


def payslip_note(lang, company):
    body = translate(lang, "Your confidential payslip is attached.",
                     "Im Anhang erhalten Sie Ihre vertrauliche Lohnabrechnung.",
                     "Votre fiche de salaire confidentielle est en pièce jointe.",
                     "In allegato trova la sua busta paga riservata.")
    return f"{body}\n\n{company}"


@bp.post("/api/payroll/<int:slip_id>/email-draft")
@bp.post("/api/payroll/generated/<int:slip_id>/email-draft", defaults={"generated": True})
@limiter.limit("30 per minute")
def email_draft(slip_id, generated=False):
    from .salary_pdf import render_slip, title

    row = scoped(GeneratedPayslip if generated else Payslip).filter_by(id=slip_id).with_for_update().first_or_404()
    if not generated and row.voided_at:
        abort(409, _tr("This payslip was voided.", "Diese Abrechnung wurde storniert.",
                       "Cette fiche a été annulée.", "Questo cedolino è stato stornato."))
    person = row.snapshot["employee"]
    lang = person["language"]
    data = _payload({"email"}) if request.content_length else {}
    recipient = email(data.get("email") or person["email"])
    period = (row.snapshot["pay"]["start"] + " – " + row.snapshot["pay"]["end"]
              if generated else f"{row.period_end:%Y-%m}")
    suffix = f"-{row.employee_id}-{row.id}" if generated else f"-{row.employee_id}-v{row.revision}"
    result = message_file(number=period, kind="payslip", subject=f"{title(lang)} {period}",
                          body=payslip_note(lang, row.snapshot["company"]["name"]),
                          recipient=recipient, pdf=render_slip(row), suffix=suffix)
    audit("payslip_draft_prepared", details={"generated_id" if generated else "payslip_id": row.id})
    db.session.commit()
    return result


@bp.route("/api/payroll/<int:slip_id>/delivery", methods=["GET", "POST"])
@bp.route("/api/payroll/generated/<int:slip_id>/delivery", defaults={"generated": True}, methods=["GET", "POST"])
@limiter.limit("8 per minute", methods=["POST"])
def pay_delivery(slip_id, generated=False):
    from .payroll_mail import deliver

    return deliver(slip_id, generated)


@bp.get("/payroll/export.zip")
@limiter.limit("6 per minute")
def export():
    from .salary_pdf import render_slip

    end = _month(request.args.get("month"))
    rows = scoped(Payslip).filter_by(period_end=end, voided_at=None).order_by(Payslip.employee_id).all()
    if not rows:
        abort(404)
    if len(rows) > 100:
        abort(413)
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
        for row in rows:
            archive.writestr(_filename(row) + ".pdf", render_slip(row))
    output.seek(0)
    return send_file(output, mimetype="application/zip", as_attachment=True,
                     download_name=f"Joju-{end:%Y-%m}.zip", conditional=False)
