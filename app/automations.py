"""Private work queue for administrators. Recurrence defaults to drafts.

Review tasks are projections of the current business records, never copies of a
payment ledger. A changing version invalidates a reminder or quote approval.
"""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial

import click
from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, session, url_for
from flask_login import login_required, login_user
from sqlalchemy import and_, cast, exists, func, String
from sqlalchemy.orm import aliased, load_only
from werkzeug.exceptions import NotFound, UnprocessableEntity

from . import reminders
from .access import audit, membership, org_id, require_write, scoped
from .expenses import receipt_linked
from .extensions import db, limiter
from .finance import number
from .i18n import BUSINESS_ZONE, business_today, format_date, format_decimal, translate
from .models import (
    AuditEvent, BankImport, BusinessProfile, Customer, Invoice, InvoiceReminder, Membership,
    Organization, Payment, Receipt, User, utc_timestamp,
)
from .payroll import Employee, Payslip
from .projects import Project, TimeEntry
from .services import (
    QUOTE_KEY_PREFIX, catalog_record, conversion_key, create_draft, item_dict,
)
from .validation import integer, iso_date

bp = Blueprint("automations", __name__)
RULES = ("reminders", "accepted", "followup", "receipts", "hours", "payments", "reports", "payroll")
DEFAULTS = {**dict.fromkeys(RULES, True), "days": 7, "wait": 10, "auto_quote": False}


class AutomationSettings(db.Model):
    __tablename__ = "automation_settings"
    organization_id = db.Column(db.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    paused = db.Column(db.Boolean, nullable=False, default=False)
    rules = db.Column(db.JSON, nullable=False, default=dict)
    version = db.Column(db.Integer, nullable=False)
    __mapper_args__ = {"version_id_col": version}


class InvoiceSchedule(db.Model):
    __tablename__ = "invoice_schedules"
    organization_id = db.Column(db.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    source_id = db.Column(db.ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True)
    next_date = db.Column(db.Date, nullable=False)
    anchor = db.Column(db.Integer, nullable=False)
    months = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    auto_issue = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    last_month = db.Column(db.Date)
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    version = db.Column(db.Integer, nullable=False)
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        db.CheckConstraint("anchor BETWEEN 1 AND 31", name="valid_anchor"),
        db.Index(None, "enabled", "next_date"),
    )


class InboxSnooze(db.Model):
    __tablename__ = "inbox_snoozes"
    organization_id = db.Column(db.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    invoice_id = db.Column(db.ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True)
    document_version = db.Column(db.Integer, nullable=False)
    until = db.Column(db.Date, nullable=False)


def automations_paused(organization_id):
    return bool(db.session.scalar(db.select(AutomationSettings.paused)
                                  .where(AutomationSettings.organization_id == organization_id)))


def billing_status(invoice):
    """Read current automation state together whenever an owner refreshes an invoice."""
    from .delivery import FollowUp

    rule, reminder, paused = (scoped(Invoice).filter_by(id=invoice.id)
        .outerjoin(InvoiceSchedule, and_(InvoiceSchedule.organization_id == Invoice.organization_id,
                                         InvoiceSchedule.source_id == Invoice.id))
        .outerjoin(FollowUp, and_(FollowUp.organization_id == Invoice.organization_id,
                                  FollowUp.invoice_id == Invoice.id))
        .outerjoin(AutomationSettings, AutomationSettings.organization_id == Invoice.organization_id)
        .with_entities(InvoiceSchedule, FollowUp.next_date, AutomationSettings.paused).one())
    return {
        "paused": bool(paused),
        "schedule": {"enabled": rule.enabled, "auto_issue": rule.auto_issue,
                     "next_date": rule.next_date.isoformat()} if rule else None,
        "reminder": reminder.isoformat() if reminder else None,
    }


@bp.before_request
def owner():
    if request.endpoint != "automations.recipes":
        return _authorize()


@login_required
def _authorize():
    require_write(owner=True)
    if request.method == "POST" and request.args.get("workspace") != str(org_id()):
        abort(409, "Reload the active workspace.")


@bp.get("/automation-recipes")
def recipes():
    return render_template("automations_recipes.html")


def _settings(*, lock=False):
    # Serialise first inserts too, including when two different administrators
    # open the same company's inbox while a scheduler is running.
    if lock:
        query = Organization.query.filter_by(id=org_id())
        if db.engine.dialect.name == "sqlite":
            query.update({Organization.name: Organization.name}, synchronize_session=False)
        query.with_for_update().one()
    return scoped(AutomationSettings).populate_existing().one_or_none()


def _guard():
    settings = _settings(lock=True)
    if settings and settings.paused:
        abort(409, "Automations are paused.")
    return {**DEFAULTS, **(settings.rules if settings else {})}


def _version(row):
    if integer(request.form.get("version"), "version") != (row.version if row else 0):
        abort(409, "This record changed. Reload the inbox.")


def _navigate(path):
    if request.accept_mimetypes.best == "application/json":
        return jsonify(next=path)
    return redirect(path, code=303)


def _return(tab=""):
    return _navigate(url_for("automations.inbox", workspace=org_id(), _anchor=tab or None))


@bp.post("/automations/rules")
def save_rules():
    row = _settings(lock=True)
    _version(row)
    if not row:
        row = AutomationSettings(organization_id=org_id(), rules={}, paused=False)
        db.session.add(row)
    action = request.form.get("action")
    if action in ("pause", "resume"):
        row.paused = action == "pause"
        if row.paused:
            from .mcp_oauth import revoke_workspace
            revoke_workspace(org_id())
        audit("automation_" + action)
    elif action == "rules":
        rules = {name: request.form.get(name) == "on" for name in (*RULES, "auto_quote")}
        for field in ("days", "wait"):
            rules[field] = integer(request.form.get(field), field, 1, 365)
        row.rules = rules
        audit("automation_rules", details=rules)
    else:
        abort(422)
    db.session.commit()
    return _return("rules")


def _next_date(day, anchor, months=1):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    month += 1
    return date(year, month, min(anchor, monthrange(year, month)[1]))


def auto_quote_enabled():
    """Lock grants and workspace before the quote, as in manual review."""
    if membership().role != "owner":
        return False
    settings = _settings()
    if not settings or settings.paused or not settings.rules.get("auto_quote"):
        return False
    require_write(owner=True)
    current = _settings(lock=True)
    return bool(current and not current.paused and current.rules.get("auto_quote"))


def accepted_by_owner(quote):
    """Called after the automation, owner and quote rows have been checked."""
    if quote.filing != "active":
        return
    key = conversion_key(quote.id)
    if not scoped(Invoice).filter_by(client_id=key).first():
        draft = create_draft("invoice", client_id=key, source=quote)
        audit("automation_quote", invoice=draft, details={"source": quote.id})


def _source_customer(source):
    if source.kind != "invoice" or source.state != "issued" or source.filing != "active":
        return None
    if source.customer_id:
        customer = scoped(Customer).filter_by(id=source.customer_id, archived=False).first()
        return catalog_record(customer) if customer else None
    if source.customer and source.customer.get("name"):
        return source.customer


@bp.post("/automations/schedule")
def schedule():
    configure_schedule(request.form)
    return _return("schedule")


def configure_schedule(values):
    _settings(lock=True)
    query = scoped(Invoice).filter_by(kind="invoice")
    if "number" in values:
        query = query.filter_by(number=values["number"].strip())
    else:
        query = query.filter_by(id=integer(values.get("source"), "source", 1))
    source = query.with_for_update().first_or_404()
    row = scoped(InvoiceSchedule).filter_by(source_id=source.id).one_or_none()
    if integer(values.get("version"), "version") != (row.version if row else 0):
        abort(409, "This schedule has changed.")
    action = values.get("action")
    if action == "stop" and row:
        row.enabled = False
    elif action == "start":
        first = iso_date(values.get("first"), "first")
        if first < business_today() or first.year > 9998 or not _source_customer(source):
            abort(409, "Choose an active invoice, customer and upcoming date.")
        if not row:
            row = InvoiceSchedule(organization_id=org_id(), source_id=source.id)
            db.session.add(row)
        if row.last_month and first.replace(day=1) <= row.last_month:
            abort(409, "This month has already been billed.")
        # Editing an amount-independent setting on a February occurrence
        # must not silently turn an end-of-month schedule into a 28th schedule.
        if first != row.next_date:
            row.anchor = first.day
        row.enabled, row.next_date = True, first
        row.months = integer(values.get("months", 1), "months", 1, 12)
        if row.months not in (1, 3, 6, 12):
            abort(422)
        row.auto_issue = values.get("auto_issue") == "on"
    else:
        abort(422)
    audit("automation_" + action, invoice=source, details={"date": row.next_date.isoformat()})
    db.session.commit()
    return row


def _due(today):
    return scoped(InvoiceSchedule).filter(InvoiceSchedule.enabled.is_(True), InvoiceSchedule.next_date <= today)


def pause_schedule(source, *, invalid=False):
    """Called with the source invoice locked. Restoring a file never resumes billing."""
    row = scoped(InvoiceSchedule).filter_by(source_id=source.id, enabled=True).with_for_update().first()
    if row:
        row.enabled = False
        audit("automation_inactive" if invalid else "automation_stop", invoice=source)


def _generate(row, source, today):
    from .lifecycle import issue_document

    customer = _source_customer(source)
    if not customer:
        pause_schedule(source, invalid=True)
        return False
    month = today.replace(day=1)
    row.next_date = _next_date(today, row.anchor, row.months)
    key = f"monthly:{source.id}:{month.isoformat()}"
    if row.last_month == month or scoped(Invoice).filter_by(client_id=key).with_entities(Invoice.id).first():
        return False
    row.last_month = month
    # Keep agreed rates, never stale payment details, signatures or attachments.
    copy = ("terms", "tax_inclusive", "language", "discount_type", "title", "notes", "conditions")
    values = {k: source.options[k] for k in copy if k in source.options}
    draft = create_draft("invoice", client_id=key, initial={
        **values, "issue_date": today.isoformat(),
        "due_date": (today + timedelta(days=source.options["terms"])).isoformat(),
        "currency": source.currency, "discount": number(source.discount), "shipping": number(source.shipping),
        "customer": customer, "items": [item_dict(item) for item in source.items],
    })
    if row.auto_issue:
        try:
            with db.session.begin_nested():
                issue_document(draft)
        except (ValueError, UnprocessableEntity):
            # Leave the valid draft available for the owner to fix.
            pause_schedule(source, invalid=True)
    audit("automation_issued" if draft.state == "issued" else "automation_draft",
          invoice=draft, details={"source": source.id, "month": month.isoformat()})
    return True


def _prepare_monthly(today):
    """Skip missed periods and keep a bad source from blocking other schedules."""
    _guard()
    created = 0
    ids = _due(today).with_entities(InvoiceSchedule.source_id).order_by(InvoiceSchedule.source_id).all()
    for (source_id,) in ids:
        # Filing and cancellation use the same source → schedule lock order.
        source = scoped(Invoice).filter_by(id=source_id).with_for_update().one()
        row = _due(today).filter_by(source_id=source_id).with_for_update().one_or_none()
        if row:
            try:
                with db.session.begin_nested():
                    generated = _generate(row, source, today)
                created += int(generated)
            except (ValueError, NotFound, UnprocessableEntity):
                pause_schedule(source, invalid=True)
    db.session.commit()
    return created


@bp.post("/automations/prepare")
@limiter.limit("20 per minute")
def prepare():
    _prepare_monthly(business_today())
    return _return()


def run_due():
    """Prepare recurring invoices for active companies. No deliveries."""
    from .demo import DemoSession
    app = current_app._get_current_object()
    today = business_today()
    # Use a fresh session even for discovery. A scheduler may hold its own
    # advisory lock or open transaction in the surrounding context.
    with app.app_context():
        ids = db.session.scalars(db.select(InvoiceSchedule.organization_id).where(
            InvoiceSchedule.enabled.is_(True), InvoiceSchedule.next_date <= today,
            ~InvoiceSchedule.organization_id.in_(db.select(DemoSession.organization_id)),
            ~InvoiceSchedule.organization_id.in_(db.select(AutomationSettings.organization_id)
                                                 .where(AutomationSettings.paused.is_(True))),
        ).distinct()).all()
    count = failures = 0
    for oid in ids:
        # An independent context and transaction per tenant. No browser cookie
        # is issued. The existing document service still checks current grants.
        with app.app_context(), app.test_request_context(
            "/automations/prepare", base_url=app.config.get("PUBLIC_URL") or "http://localhost", method="POST"
        ):
            try:
                owner = (User.query.join(Membership, Membership.user_id == User.id)
                         .filter(Membership.organization_id == oid, Membership.role == "owner",
                                 User.disabled_at.is_(None), User.email_verified_at.is_not(None))
                         .order_by(User.id).with_for_update(of=User, read=True).first())
                if not owner or not login_user(owner):
                    continue
                session["organization_id"] = oid
                require_write(owner=True)
                count += _prepare_monthly(today)
            except Exception:
                db.session.rollback()
                failures += 1
                app.logger.error("Failed to prepare scheduled invoice drafts for workspace %s", oid)
    return count, failures


@bp.cli.command("run")
def run():
    """Prepare recurring invoices for active companies. No deliveries."""
    count, failures = run_due()
    click.echo(f"Created {count} recurring invoices.")
    if failures:
        raise click.ClickException(f"{failures} workspaces failed.")


def _reviewable(today):
    snoozed = scoped(InboxSnooze).filter(
        InboxSnooze.invoice_id == Invoice.id, InboxSnooze.document_version == Invoice.version,
        InboxSnooze.until > today).exists()
    return scoped(Invoice).filter_by(state="issued", filing="active").filter(~snoozed)


def _pending_quotes(today, rules):
    billed = aliased(Invoice)
    criteria = []
    if rules["accepted"]:
        criteria.append(Invoice.options["quote_decision"].as_string() == "accepted")
    if rules["followup"]:
        criteria.append(and_(Invoice.options["quote_decision"].as_string().is_(None),
                             Invoice.issue_date <= today - timedelta(days=rules["wait"])))
    return _reviewable(today).filter_by(kind="quote").filter(
        db.or_(*criteria) if criteria else db.false(),
        ~exists().where(billed.organization_id == Invoice.organization_id, billed.kind == "invoice",
                        billed.client_id == QUOTE_KEY_PREFIX + cast(Invoice.id, String)))


def _pending_reminders(today, rules):
    from .delivery import FollowUp
    threshold = today - timedelta(days=rules["days"])
    # A follow-up can never be prepared before the previous deadline.
    prior = scoped(InvoiceReminder).filter(
        InvoiceReminder.invoice_id == Invoice.id, InvoiceReminder.due_date > threshold).exists()
    return _reviewable(today).filter(
        Invoice.kind == "invoice", Invoice.due_date <= threshold,
        Invoice.reminder_count < 3, Invoice.total - Invoice.credited + Invoice.reminder_fees > Invoice.paid + Invoice.fees_paid,
        ~scoped(FollowUp).filter(FollowUp.invoice_id == Invoice.id, FollowUp.next_date.is_not(None)).exists(),
        ~prior, rules["reminders"])


def _check(today, rules):
    key = integer(request.form.get("invoice"), "invoice", 1)
    kind = request.form.get("kind")
    if kind not in {"invoice", "quote"}:
        abort(422)
    query = _pending_reminders(today, rules) if kind == "invoice" else _pending_quotes(today, rules)
    doc = query.filter(Invoice.id == key).with_for_update().first()
    if not doc:
        abort(409, "This task is no longer available.")
    _version(doc)
    return doc


@bp.post("/automations/approve")
def approve():
    rules = _guard()
    doc = _check(business_today(), rules)
    if doc.kind == "quote" and doc.options.get("quote_decision") == "accepted" and rules["accepted"]:
        draft = create_draft("invoice", client_id=conversion_key(doc.id), source=doc)
        audit("automation_quote", invoice=draft, details={"source": doc.id})
        db.session.commit()
        return _navigate(url_for("pages.editor", invoice_id=draft.id, workspace=org_id()))
    if doc.kind != "invoice" or request.form.get("checked") != "on":
        abort(422)
    level = integer(request.form.get("level"), "level", 1, 3)
    reminders.create(doc, {"level": level, "version": doc.version, "fee": "0",
                           "body": request.form.get("body"), "due_date": request.form.get("due")})
    audit("automation_reminder", invoice=doc, details={"level": level})
    db.session.commit()
    return _navigate(url_for("pages.detail", invoice_id=doc.id, workspace=org_id()))


@bp.post("/automations/dismiss")
def dismiss():
    rules = _guard()
    today = business_today()
    doc = _check(today, rules)
    row = scoped(InboxSnooze).filter_by(invoice_id=doc.id).first()
    if not row:
        row = InboxSnooze(organization_id=org_id(), invoice_id=doc.id)
        db.session.add(row)
    row.document_version, row.until = doc.version, today + timedelta(days=7)
    audit("automation_snooze", invoice=doc)
    db.session.commit()
    return _return()


PAY_BATCH_SIZE = 10


def _pay_candidates(end):
    # Blank dates are open-ended. Employees who joined or left during this
    # month need a manual review, so keep them in the checklist.
    booked = scoped(Payslip).filter(Payslip.employee_id == Employee.id,
                                    Payslip.period_end == end, Payslip.voided_at.is_(None)).exists()
    start = func.coalesce(Employee.details["start_date"].as_string(), "")
    stop = func.coalesce(Employee.details["end_date"].as_string(), "")
    return (scoped(Employee).filter_by(archived=False)
            .filter(~booked, start <= end.isoformat(), db.or_(stop == "", stop >= end.replace(day=1).isoformat()))
            .order_by(Employee.id))


def _pay_preview(employee, end, tr):
    from .payroll import _statement

    first = end.replace(day=1).isoformat()
    data = employee.details
    if data.get("pay_type", "monthly") != "monthly":
        return None, tr("Enter actual hours", "Arbeitsstunden erfassen", "Saisir les heures réelles", "Inserisci le ore effettive")
    if (data.get("start_date") or "") > first or (data.get("end_date") or end.isoformat()) < end.isoformat():
        return None, tr("Check partial month", "Teilmonat prüfen", "Vérifier le mois incomplet", "Verifica il mese parziale")
    try:
        if data.get("salary") and Decimal(data["salary"]) > 0:
            row, regular, bookable = _statement({
                "start":first, "end":end.isoformat(), "employee_id":employee.id, "version":employee.version,
            })
            if regular and bookable:
                # Drafts are private, ephemeral and never need a social insurance identifier.
                row.snapshot["employee"].pop("ahv_number", None)
                return row, None
    except (ValueError, InvalidOperation):
        pass
    return None, tr("Review pay settings and history", "Lohndaten und Verlauf prüfen",
                    "Vérifier le salaire et l’historique", "Verifica i dati salariali e lo storico")


@bp.get("/automations/payroll.zip")
@limiter.limit("6 per minute")
def payroll_preview():
    """Prepare owner-only review copies without saving generated or booked payslips."""
    from io import BytesIO
    from zipfile import ZipFile

    from flask import send_file

    from .access import require_payroll
    from .payroll import _month, _profile
    from .salary_pdf import render_slip

    require_payroll()
    profile = _profile()
    settings = _settings()
    if settings and (settings.paused or not settings.rules.get("payroll", True)):
        abort(403)
    month = business_today().isoformat()[:7]
    if request.args.get("workspace") != str(org_id()) or request.args.get("month") != month:
        abort(409, "Reload this month’s inbox.")
    end = _month(month)
    batch = integer(request.args.get("batch", 1), "batch", 1, 100000)
    people = _pay_candidates(end).offset((batch - 1) * PAY_BATCH_SIZE).limit(PAY_BATCH_SIZE).all()
    if not people:
        abort(404)
    tr = partial(translate, profile["language"])
    checklist = [month + " · " + tr(
        "Drafts only. Review before booking.", "Nur Entwürfe. Vor dem Verbuchen prüfen.",
        "Brouillons à vérifier avant comptabilisation.", "Bozze da verificare prima della registrazione.")]
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for employee in people:
            name = " ".join(employee.details["name"].split())
            row, reason = _pay_preview(employee, end, tr)
            if reason:
                checklist.append(f"\n{name} · {reason}")
                continue
            filename = f"Draft-{month}-{employee.id}.pdf"
            archive.writestr(filename, render_slip(row, draft=True))
            checklist.append(f"\n{name} · {filename}")
            checklist.extend("  - " + warning for warning in row.snapshot["pay"]["warnings"])
        archive.writestr("Review.txt", "\n".join(checklist).encode("utf-8-sig"))
    stream.seek(0)
    return send_file(stream, mimetype="application/zip", as_attachment=True, conditional=False,
                     download_name=f"Joju-Drafts-{month}-{batch}.zip")


def _suggestions(today, rules, profile):
    """Quick links to existing review screens, with period and workspace bound."""
    start = today.replace(day=1)
    prev_end = start - timedelta(days=1)
    month_end = _next_date(start, 1) - timedelta(days=1)
    work = {}
    if rules["hours"]:
        queries = (scoped(TimeEntry).join(Project, Project.id == TimeEntry.project_id)
                   .filter(Project.organization_id == org_id(), TimeEntry.billable.is_(True),
                           TimeEntry.invoice_id.is_(None), TimeEntry.seconds.is_not(None), TimeEntry.day <= today)
                   .with_entities(Project.id, Project.name, func.sum(TimeEntry.seconds))
                   .group_by(Project.id, Project.name).order_by(Project.name, Project.id))
        work["hours"] = [(pid, name, f"{seconds // 3600}:{seconds // 60 % 60:02d}")
                         for pid, name, seconds in queries.limit(5)]
    if rules["receipts"]:
        work["receipts"] = (scoped(Receipt).filter_by(archived=False).filter(~receipt_linked())
                            .order_by(Receipt.id.desc()).limit(5).all())
    if rules["payments"]:
        work["payments"] = scoped(Payment).filter(
            Payment.created_at >= utc_timestamp_cutoff(today - timedelta(days=6))).count()
    if rules["reports"]:
        work["report"] = url_for("reports.statistics", view="business", start=prev_end.replace(day=1),
                                 end=prev_end, currency=profile["currency"], workspace=org_id())
    if rules["payroll"] and profile["country"] == "CH" and month_end.year in (2026, 2027):
        work["payroll"] = _pay_candidates(month_end).count()
        work["batches"] = (work["payroll"] + PAY_BATCH_SIZE - 1) // PAY_BATCH_SIZE
    return work


def utc_timestamp_cutoff(day):
    from datetime import datetime, time
    return utc_timestamp(datetime.combine(day, time.min, tzinfo=BUSINESS_ZONE))


def _date_from_utc(timestamp):
    return utc_timestamp(timestamp).astimezone(BUSINESS_ZONE).date()


@bp.get("/automations")
def inbox():
    today = business_today()
    profile = scoped(BusinessProfile).one().details
    settings = _settings()
    paused = bool(settings and settings.paused)
    rules = {**DEFAULTS, **(settings.rules if settings else {})}
    columns = (Invoice.id, Invoice.number, Invoice.customer, Invoice.currency, Invoice.total)
    scheduled = (scoped(InvoiceSchedule).join(Invoice, and_(
        Invoice.id == InvoiceSchedule.source_id, Invoice.organization_id == InvoiceSchedule.organization_id))
        .filter(Invoice.state == "issued", Invoice.filing == "active")
        .add_entity(Invoice).options(load_only(*columns))
        .order_by(InvoiceSchedule.enabled.desc(), InvoiceSchedule.next_date).all())
    issued = scoped(Invoice).filter_by(kind="invoice", state="issued", filing="active").options(load_only(*columns))
    available = issued.filter(
        ~scoped(InvoiceSchedule).filter(InvoiceSchedule.source_id == Invoice.id).exists())
    sources = available.order_by(Invoice.id.desc()).limit(100).all()
    source_id = request.args.get("source", type=int)
    selected_rule, selected_source = next(((r, doc) for r, doc in scheduled if doc.id == source_id), (None, None))
    if source_id and not selected_source:
        selected_source = issued.filter_by(id=source_id).first()
    earliest = today
    if selected_rule and selected_rule.last_month:
        earliest = max(today, _next_date(selected_rule.last_month, 1))
    suggested = max(earliest, selected_rule.next_date) if selected_rule else _next_date(today, today.day)
    history = (scoped(AuditEvent).filter(AuditEvent.action.startswith("automation_", autoescape=True))
               .order_by(AuditEvent.id.desc()).limit(25).all())
    drafts, letters, quotes = [], [], []
    if not paused:
        drafts = (scoped(Invoice).filter_by(kind="invoice", state="draft", filing="active")
                  .options(load_only(*columns, Invoice.issue_date))
                  .filter(db.or_(Invoice.client_id.startswith("monthly:"), Invoice.client_id.startswith(QUOTE_KEY_PREFIX)))
                  .order_by(Invoice.id.desc()).limit(25).all())
        quotes = _pending_quotes(today, rules).order_by(Invoice.issue_date, Invoice.id).limit(25).all()
        pending = _pending_reminders(today, rules).order_by(Invoice.due_date, Invoice.id).limit(25).all()
        latest = {r.invoice_id: r for r in scoped(InvoiceReminder).filter(
            InvoiceReminder.invoice_id.in_([doc.id for doc in pending])).order_by(InvoiceReminder.level)}
        for doc in pending:
            defaults = list(reminders._defaults(doc, today, latest.get(doc.id)))
            letters.append((doc, defaults[doc.reminder_count]))
    imported = scoped(BankImport).order_by(BankImport.id.desc()).first() if letters else None
    return render_template(
        "automations.html", settings=settings, paused=paused, rules=rules,
        scheduled=scheduled, sources=sources, today=today, suggested=suggested, earliest=earliest,
        selected_source=selected_source, selected_rule=selected_rule,
        due=not paused and any(r.enabled and r.next_date <= today for r, _ in scheduled),
        drafts=drafts, letters=letters, quotes=quotes, history=history, oid=org_id(),
        imported=_date_from_utc(imported.created_at) if imported else None,
        work=_suggestions(today, rules, profile) if not paused else {},
        day=partial(format_date, pattern=profile.get("date_format")), localday=_date_from_utc,
        amount=partial(format_decimal, language=profile["language"]),
    )
