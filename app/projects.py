"""Project budgets, personal timers, team timesheets and draft billing."""

import hashlib
from datetime import timezone
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO

from flask import Blueprint, abort, jsonify, render_template, request, send_file
from flask_login import current_user, login_required
from sqlalchemy import CheckConstraint, Index, case, func

from .access import audit, membership, org_id, require_write, scoped
from .extensions import db, limiter
from .finance import decimal, number
from .i18n import BUSINESS_ZONE, business_today, format_date, translate
from .models import Attachment, Membership, TenantRecord, User, utcnow
from .services import (
    apply_document, catalog_record, create_draft, default_taxes, draft_contact, get_profile, serialize_invoice,
)
from .validation import choice, combined_rate, integer, iso_date, object_data, text
from .workbooks import workbook

bp = Blueprint("projects", __name__)


class Project(TenantRecord, db.Model):
    __tablename__ = "projects"
    name = db.Column(db.String(160), nullable=False)
    customer = db.Column(db.String(160), nullable=False, default="")
    status = db.Column(db.String(16), nullable=False, default="active")
    budget_minutes = db.Column(db.Integer)
    version = db.Column(db.Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        CheckConstraint("status IN ('active', 'paused', 'completed')", name="valid_status"),
        CheckConstraint("budget_minutes > 0", name="positive_budget"),
        Index(None, "organization_id", "status", "name"),
    )


class TimeEntry(TenantRecord, db.Model):
    __tablename__ = "time_entries"
    project_id = db.Column(db.ForeignKey("projects.id"), nullable=False)
    user_id = db.Column(db.ForeignKey("users.id"), nullable=False)
    day = db.Column(db.Date, nullable=False)
    description = db.Column(db.String(1000), nullable=False, default="")
    billable = db.Column(db.Boolean, nullable=False, default=True)
    seconds = db.Column(db.Integer)
    started_at = db.Column(db.DateTime(timezone=True))
    invoice_id = db.Column(db.ForeignKey("invoices.id", ondelete="SET NULL"))
    version = db.Column(db.Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        CheckConstraint("seconds > 0", name="positive_duration"),
        CheckConstraint("seconds IS NOT NULL OR started_at IS NOT NULL", name="timer_start"),
        Index(None, "organization_id", "user_id", "day"),
        Index(None, "organization_id", "project_id", "day"),
        Index("uq_time_entries_running", "organization_id", "user_id", unique=True,
              sqlite_where=seconds.is_(None), postgresql_where=seconds.is_(None)),
    )


def _manager():
    member = membership()
    return member.role == "owner" or (member.role == "editor" and member.permissions is None)


def _team():
    return _manager() or membership().role == "viewer"


def _can_track(member):
    if member is None:
        return False
    return member.role == "owner" or (
        member.role == "editor" and (
            member.permissions is None or
            (isinstance(member.permissions, list) and "projects" in member.permissions)
        )
    )


def _lock_members(*user_ids):
    # Stable lock order also handles two admins recording time for each other.
    query = Membership.query.filter_by(organization_id=org_id()).filter(Membership.user_id.in_(set(user_ids)))
    if db.engine.dialect.name == "sqlite":
        query.update({"role": Membership.role}, synchronize_session=False)
    rows = query.order_by(Membership.user_id).with_for_update().populate_existing()
    return {member.user_id: member for member in rows}


@bp.before_request
@login_required
def authorize():
    member = membership()
    if member.role != "viewer" and not _can_track(member):
        abort(403)
    if request.method in {"POST", "PATCH", "DELETE"}:
        require_write()


def _payload(*allowed):
    data = object_data(request.get_json())
    if set(data) - set(allowed):
        raise ValueError("Unexpected field.")
    return data


def _check_version(row, data):
    if row.version != integer(data.get("version"), "version", 1):
        abort(409, "The record changed or already exists. Reload before saving.")


def _tr(*labels):
    return translate(get_profile()["language"], *labels)


def _active(project_id):
    return scoped(Project).filter_by(
        id=integer(project_id, "project", 1), status="active",
    ).with_for_update().first_or_404()


def _project_data(project, seconds=0):
    result = dict(id=project.id, name=project.name, status=project.status)
    if _team():
        result.update(customer=project.customer, budget_minutes=project.budget_minutes,
                      version=project.version, seconds=seconds)
    return result


def _projects():
    projects = scoped(Project).order_by(Project.name, Project.id)
    if not _team():
        return [_project_data(p) for p in projects.filter_by(status="active")]
    totals = dict(scoped(TimeEntry).with_entities(
        TimeEntry.project_id, func.sum(TimeEntry.seconds),
    ).filter(TimeEntry.seconds.isnot(None)).group_by(TimeEntry.project_id).all())
    return [_project_data(p, totals.get(p.id, 0)) for p in projects]


@bp.get("/projects")
def index():
    taxes = default_taxes() if _manager() else []
    return render_template("projects.html", manager=_manager(), team=_team(),
                           today=business_today().isoformat(), company_tax=number(combined_rate(taxes)),
                           company_taxes=taxes)


@bp.get("/api/projects")
def project_list():
    return jsonify(_projects())


@bp.post("/api/projects")
@bp.patch("/api/projects/<int:project_id>")
def save_project(project_id=None):
    if not _manager():
        abort(403)
    data = _payload("name", "customer", "budget_minutes", "status", "version")
    if project_id is None:
        project = Project(organization_id=org_id(), status="active")
        db.session.add(project)
    else:
        project = scoped(Project).filter_by(id=project_id).with_for_update().first_or_404()
        _check_version(project, data)
    project.name = text(data.get("name", project.name), "name", required=True)
    project.customer = text(data.get("customer", project.customer), "customer")
    project.status = choice(data.get("status", project.status), ("active", "paused", "completed"), "status")
    budget = data.get("budget_minutes", project.budget_minutes)
    project.budget_minutes = None if budget in (None, "") else integer(budget, "budget", 1)
    db.session.flush()
    audit("project_saved", details={"project_id": project.id, "status": project.status})
    seconds = scoped(TimeEntry).filter_by(project_id=project.id).with_entities(func.sum(TimeEntry.seconds)).scalar()
    db.session.commit()
    return jsonify(_project_data(project, seconds or 0)), (201 if project_id is None else 200)


def _visible():
    query = scoped(TimeEntry)
    return query if _team() else query.filter_by(user_id=current_user.id)


def _complete(filters):
    query = _visible().filter(TimeEntry.seconds.isnot(None))
    if filters.get("user_id"):
        if not _team():
            abort(403)
        query = query.filter(TimeEntry.user_id == integer(filters["user_id"], "employee", 1))
    if filters.get("project_id"):
        query = query.filter(TimeEntry.project_id == integer(filters["project_id"], "project", 1))
    start = iso_date(filters["start"], "start") if filters.get("start") else None
    end = iso_date(filters["end"], "end") if filters.get("end") else None
    if start and end and start > end:
        raise ValueError(_tr("Check the date range.", "Zeitraum prüfen.",
                             "Vérifiez la période.", "Controlla il periodo."))
    if start:
        query = query.filter(TimeEntry.day >= start)
    if end:
        query = query.filter(TimeEntry.day <= end)
    return query


def _rows(query):
    return (query.join(Project, Project.id == TimeEntry.project_id)
            .filter(Project.organization_id == org_id())
            .join(User, User.id == TimeEntry.user_id)
            .with_entities(TimeEntry, Project, User.name)
            .order_by(TimeEntry.day.desc(), TimeEntry.id.desc()))


def _entry(row, project, name):
    admin = membership().role == "owner"
    result = dict(id=row.id, project_id=row.project_id, project=project.name,
                  day=row.day.isoformat(), seconds=row.seconds, description=row.description,
                  billable=row.billable, version=row.version,
                  editable=(admin or row.user_id == current_user.id)
                  and membership().role != "viewer" and row.invoice_id is None
                  and row.seconds is not None and (project.status == "active" or _manager()))
    if _team():
        result.update(user_id=row.user_id, employee=name, invoice_id=row.invoice_id)
    if admin:
        result["reassignable"] = result["editable"] and row.started_at is None
    if row.seconds is None:
        started = row.started_at
        if started.tzinfo is None:  # SQLite stores UTC timestamps without offsets.
            started = started.replace(tzinfo=timezone.utc)
        result.update(elapsed=max(0, int((utcnow() - started).total_seconds())))
    return result


def _timer():
    running = _rows(scoped(TimeEntry).filter_by(user_id=current_user.id, seconds=None)).first()
    return _entry(*running) if running else None


def _employees():
    """Keep former employees searchable in the historical ledger."""
    users = scoped(TimeEntry).join(User, TimeEntry.user_id == User.id).with_entities(
        User.id, User.name,
    ).distinct().order_by(User.name, User.id)
    return [{"id": uid, "name": name} for uid, name in users]


def _assignees():
    """A current project grant is required even if the worker has no time yet."""
    users = db.session.query(Membership, User.name).join(User, User.id == Membership.user_id).filter(
        Membership.organization_id == org_id(),
    ).order_by(User.name, User.id)
    return [{"id": member.user_id, "name": name} for member, name in users if _can_track(member)]


def _billable(query):
    return query.filter(TimeEntry.billable.is_(True), TimeEntry.invoice_id.is_(None))


def _fingerprint(records):
    digest = hashlib.sha256()
    for row in records:
        digest.update(f"{row.id}-{row.version}.".encode("ascii"))
    return digest.hexdigest()


@bp.get("/api/projects/time")
def timesheet():
    query = _complete(request.args)
    page = integer(request.args.get("page", 1), "page", 1)
    size = 20
    count, seconds, billable, available = query.with_entities(
        func.count(TimeEntry.id), func.sum(TimeEntry.seconds),
        func.sum(case((TimeEntry.billable, TimeEntry.seconds), else_=0)),
        func.sum(case((TimeEntry.billable & TimeEntry.invoice_id.is_(None), TimeEntry.seconds), else_=0)),
    ).one()
    pages = max(1, (count + size - 1) // size)
    page = min(page, pages)
    entries = [_entry(*r) for r in _rows(query).offset(size * (page - 1)).limit(size)]
    result = dict(entries=entries, count=count, seconds=seconds or 0, billable=billable or 0,
                  page=page, pages=pages, projects=_projects(), timer=_timer(), today=business_today().isoformat())
    if _team():
        result.update(employees=_employees(), available=available or 0)
    if membership().role == "owner":
        result.update(assignees=_assignees(), my_id=current_user.id)
    if _manager() and available and request.args.get("project_id"):
        rows = _billable(query).with_entities(TimeEntry.id, TimeEntry.version).order_by(TimeEntry.id)
        result["fingerprint"] = _fingerprint(rows.yield_per(500))
    return jsonify(result)


def _details(row, data):
    row.description = text(data.get("description", row.description), "description", maximum=1000)
    billable = data.get("billable", row.billable)
    if not isinstance(billable, bool):
        raise ValueError("Invalid billable flag.")
    row.billable = billable


def _commit(row, action, code=200):
    db.session.flush()
    audit(action, details={"entry_id": row.id, "project_id": row.project_id, "user_id": row.user_id})
    db.session.commit()
    return jsonify(_entry(*_rows(_visible().filter_by(id=row.id)).one())), code


@bp.post("/api/projects/time")
@bp.patch("/api/projects/time/<int:entry_id>")
@bp.delete("/api/projects/time/<int:entry_id>")
def save_entry(entry_id=None):
    assignment = ("user_id",) if membership().role == "owner" and request.method != "DELETE" else ()
    data = _payload("project_id", "day", "description", "billable", "seconds", "version", *assignment)
    user_id = integer(data.get("user_id", current_user.id), "employee", 1)
    members = _lock_members(current_user.id, user_id)
    actor = members.get(current_user.id)
    if not _can_track(actor):
        abort(403)
    admin = actor.role == "owner"
    if "user_id" in data and not admin:
        abort(403)
    if entry_id is None:
        row = TimeEntry(organization_id=org_id(), user_id=current_user.id, billable=True)
    else:
        query = scoped(TimeEntry).filter_by(id=entry_id)
        if not admin:
            query = query.filter_by(user_id=current_user.id)
        row = query.first_or_404()
        _check_version(row, data)
        if row.invoice_id is not None or row.seconds is None:
            abort(409, "This time entry is locked.")
        if not _manager():
            _active(row.project_id)
        if request.method == "DELETE":
            audit("time_deleted", details={"entry_id": row.id, "project_id": row.project_id,
                                           "user_id": row.user_id})
            db.session.delete(row)
            db.session.commit()
            return "", 204
    if "user_id" in data:
        if row.started_at is not None:
            abort(409, _tr("A timer stays with the person who started it.",
                            "Der Timer bleibt der Person zugeordnet, die ihn gestartet hat.",
                            "Le minuteur reste associé à la personne qui l’a démarré.",
                            "Il timer rimane associato alla persona che lo ha avviato."))
        if not _can_track(members.get(user_id)):
            abort(409, _tr("Select a team member with project access.",
                            "Wähle einen Mitarbeiter mit Projektzugriff.",
                            "Choisissez un membre ayant accès aux projets.",
                            "Scegli un collaboratore con accesso ai progetti."))
        row.user_id = user_id
    project_id = integer(data.get("project_id", row.project_id), "project", 1)
    if row.project_id != project_id or not _manager():
        row.project_id = _active(project_id).id
    if "day" in data or entry_id is None:
        row.day = iso_date(data.get("day"), "work")
    if row.day > business_today():
        raise ValueError(_tr("Choose today or earlier.", "Heute oder früher wählen.",
                             "Choisissez une date passée ou aujourd’hui.", "Scegli oggi o un giorno precedente."))
    row.seconds = integer(data.get("seconds", row.seconds), "seconds", 1, max(86400, row.seconds or 0))
    _details(row, data)
    db.session.add(row)
    return _commit(row, "time_saved", 201 if entry_id is None else 200)


@bp.post("/api/projects/timer/start")
def start():
    data = _payload("project_id", "description", "billable")
    # A timer must not start after access has been withdrawn concurrently.
    if not _can_track(_lock_members(current_user.id).get(current_user.id)):
        abort(403)
    project = _active(data.get("project_id"))
    now = utcnow()
    row = TimeEntry(organization_id=org_id(), user_id=current_user.id, project_id=project.id,
                    started_at=now, day=now.astimezone(BUSINESS_ZONE).date(), billable=True)
    _details(row, data)
    db.session.add(row)
    # The partial unique index guarantees one running timer per person and workspace.
    return _commit(row, "timer_started", 201)


def _stop_clock(row):
    started = row.started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    row.seconds = max(1, int((utcnow() - started).total_seconds()))


def close_staff_timer(user_id):
    """Keep the elapsed time in the same transaction that removes access."""
    row = scoped(TimeEntry).filter_by(user_id=user_id, seconds=None).with_for_update().first()
    if row:
        _stop_clock(row)
        audit("timer_stopped_on_access_change", details={"entry_id": row.id, "project_id": row.project_id})


@bp.post("/api/projects/timer/<int:entry_id>/stop")
def stop(entry_id):
    row = scoped(TimeEntry).filter_by(id=entry_id, user_id=current_user.id).with_for_update().first_or_404()
    if row.seconds is not None:
        abort(409, "This timer has stopped.")
    _stop_clock(row)
    return _commit(row, "timer_stopped")


def _hours(seconds):
    return (Decimal(seconds) / 3600).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _attach_report(invoice, project, entries, *, include_employees=False):
    """Only the explicitly requested employee column can identify workers."""
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher
    from .rendering import _print_styles
    from .uploads import MAX_PAGES

    def elapsed(seconds):
        hours, rest = divmod(seconds, 3600)
        return f"{hours:02}:{rest // 60:02}:{rest % 60:02}"

    # Group by ID, not display name. Two employees may share their name.
    totals = {}
    for entry in entries:
        key = (entry.day, entry.user_id if include_employees else None)
        totals[key] = totals.get(key, 0) + entry.seconds
    names = {}
    if include_employees:
        # The report reflects the selected historical entries, including former staff.
        names = dict(db.session.query(User.id, User.name).filter(
            User.id.in_({entry.user_id for entry in entries})
        ).all())
    ordered = sorted(totals, key=lambda key: (key[0], names.get(key[1], "").casefold(), key[1]))
    rows = [(format_date(day, invoice.options["date_format"]), names.get(uid, ""), elapsed(totals[day, uid]))
            for day, uid in ordered]
    markup = render_template("documents/timesheet.html", styles=_print_styles(),
                             project=project.name, number=invoice.number, rows=rows,
                             company=invoice.business["name"], paper=invoice.branding["paper"],
                             include_employees=include_employees, total=elapsed(sum(totals.values())))
    report = HTML(string=markup, url_fetcher=URLFetcher(allowed_protocols={"data"})).render()
    if len(report.pages) > MAX_PAGES:
        raise ValueError(_tr("Choose a shorter period.", "Kürzeren Zeitraum wählen.",
                             "Choisissez une période plus courte.", "Seleziona un periodo più breve."))
    label = _tr("Timesheet", "Stundenrapport", "Relevé des heures", "Rapporto ore")
    file = Attachment(organization_id=invoice.organization_id, invoice_id=invoice.id,
                      name=f"{label}.pdf", append_to_pdf=True, mime_type="application/pdf",
                      content=report.write_pdf(), page_count=len(report.pages))
    db.session.add(file)
    audit("attachment_added", invoice=invoice, details={"detail": file.name})


@bp.post("/api/projects/<int:project_id>/invoice")
def draft(project_id):
    # Serialize billing against an account losing manager access. Like time
    # entry edits, take the membership lock before touching the project.
    if current_user.id not in _lock_members(current_user.id) or not _manager():
        abort(403)
    data = _payload("user_id", "start", "end", "rate", "tax", "taxes", "fingerprint", "version", "timesheet",
                    "include_employees", "customer")
    timesheet = data.get("timesheet", False)
    include_employees = data.get("include_employees", False)
    if type(timesheet) is not bool or type(include_employees) is not bool or (include_employees and not timesheet):
        abort(400)
    project = scoped(Project).filter_by(id=project_id).with_for_update().first_or_404()
    _check_version(project, data)
    contact = None
    if "customer" in data:
        # The selection is a concurrency check only. Never accept a name match
        # or use browser-supplied terms, currency or addresses on the draft.
        selected = object_data(data["customer"])
        contact = draft_contact(selected.get("id"), lock=True)
        if catalog_record(contact) != selected:
            abort(409, _tr("Customer details changed. Select the customer again.",
                           "Kundendaten geändert. Wähle den Kunden erneut aus.",
                           "Les coordonnées ont changé. Sélectionnez à nouveau le client.",
                           "I dati sono cambiati. Seleziona di nuovo il cliente."))
    rate = decimal(data.get("rate"), label="Price")
    if not rate:
        raise ValueError(_tr("Enter an hourly rate.", "Stundensatz eingeben.",
                             "Saisissez un tarif horaire.", "Inserisci una tariffa oraria."))
    taxes = {key: data[key] for key in ("tax", "taxes") if key in data}
    query = _billable(_complete({**data, "project_id": project_id}))
    records = query.order_by(TimeEntry.id).with_for_update().all()
    # Never silently invoice new or edited work since the last timesheet review.
    if not records or data.get("fingerprint") != _fingerprint(records):
        abort(409, _tr("Time entries changed. Refresh and review the hours.",
                       "Einträge geändert. Aktualisieren und Stunden prüfen.",
                       "Les saisies ont changé. Actualisez et vérifiez les heures.",
                       "Le ore sono cambiate. Aggiorna e verifica il totale."))
    seconds = sum(row.seconds for row in records)
    invoice = create_draft("invoice", customer=contact)
    document = serialize_invoice(invoice)
    if contact is None and project.customer:
        document["customer"] = {"name": project.customer, "currency": document["currency"],
                                "terms": document["terms"]}
    # The invoice line never includes personal information or internal notes.
    document["items"] = [{"name": project.name, "unit": "h", "quantity": number(_hours(seconds)),
                          "price": number(rate), **taxes}]
    apply_document(invoice, document)
    if timesheet:
        _attach_report(invoice, project, records, include_employees=include_employees)
    for row in records:
        row.invoice_id = invoice.id
    audit("project_time_imported", invoice=invoice, details={
        "project_id": project.id, "entries": len(records), "seconds": seconds,
        "timesheet": timesheet, "include_employees": include_employees,
    })
    db.session.commit()
    return jsonify(id=invoice.id, url=f"/invoices/{invoice.id}/edit"), 201


@bp.get("/projects/export.xlsx")
@limiter.limit("10 per minute")
def export():
    if not _team():
        abort(403)
    language = get_profile()["language"]

    def tr(*labels):
        return translate(language, *labels)

    headers = (
        tr("Date", "Datum", "Date", "Data"),
        tr("Employee", "Mitarbeiter", "Collaborateur", "Collaboratore"),
        tr("Project", "Projekt", "Projet", "Progetto"),
        tr("Customer", "Kunde", "Client", "Cliente"),
        tr("Description", "Beschreibung", "Description", "Descrizione"),
        tr("Hours", "Stunden", "Heures", "Ore"),
        tr("Seconds", "Sekunden", "Secondes", "Secondi"),
        tr("Billable", "Verrechenbar", "Facturable", "Fatturabile"),
        tr("Invoice ID", "Rechnungs-ID", "ID de facture", "ID fattura"),
    )
    rows = _rows(_complete(request.args)).yield_per(500)
    data = workbook(tr("Time entries", "Zeiteinträge", "Saisies de temps", "Ore registrate"), headers, (
        (row.day, name, project.name, project.customer, row.description, _hours(row.seconds), row.seconds,
         tr("Yes", "Ja", "Oui", "Sì") if row.billable else tr("No", "Nein", "Non", "No"), row.invoice_id)
        for row, project, name in rows
    ))
    return send_file(BytesIO(data), as_attachment=True, download_name="time.xlsx")
