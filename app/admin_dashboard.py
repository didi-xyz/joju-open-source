"""Platform administration. Select account metadata and aggregate activity only."""

from datetime import timedelta

from flask import abort, render_template, request
from sqlalchemy import and_, case, func, or_, select

from .access import MODULES
from .auth import DEMO_CREDENTIALS
from .demo import DEMO_DOMAIN, DemoSession
from .extensions import db
from .i18n import BUSINESS_ZONE
from .models import AdminEvent, AuditEvent, Invoice, Membership, Organization, Receipt, User, utc_timestamp, utcnow
from .production import database_size
from .presence import invoice_activity_today, public_views, snapshot
from .trust import ContactRequest, REQUEST_TTL, operator_details

PAGE_SIZE = 20
SIGN_INS = ("registered", "signed_in", "identity_linked", "team_accepted", "bookkeeper_accepted")
ROLES = {"owner": "Administrator", "editor": "Staff", "viewer": "Bookkeeper"}
ACTIONS = {
    "operator_published": "Public contact details updated",
    "enabled": "Account enabled", "disabled": "Account disabled",
    "login": "Admin signed in", "logout": "Admin signed out",
    "enrolled": "Admin enrolled", "login_failed": "Failed admin sign-in",
    "setup_requested": "Admin setup requested", "recovery_used": "Recovery code used",
    "session_revoked": "Admin session revoked", "password_changed": "Admin password changed",
}


def _real_user():
    from .auth import CLOSED_DOMAIN
    email = func.lower(User.email)
    return and_(
        email.not_in(tuple(DEMO_CREDENTIALS)), ~email.endswith(DEMO_DOMAIN), ~email.endswith(CLOSED_DOMAIN),
        ~select(DemoSession.user_id).where(DemoSession.user_id == User.id).exists(),
    )


def _adoption():
    """Aggregate existing activity without selecting company names, credentials or event payloads."""
    from .integrations import ApiKey

    until = utcnow()
    since = until - timedelta(days=30)
    address = func.lower(User.email)
    reserved = (".test", ".invalid", ".example", ".localhost",
                "@example.com", "@example.org", "@example.net")
    eligible = (
        select(Membership.organization_id.label("oid"))
        .join(User, User.id == Membership.user_id)
        .where(Membership.role == "owner", User.email_verified_at.is_not(None),
               User.disabled_at.is_(None), _real_user(),
               ~or_(*(address.endswith(suffix) for suffix in reserved)),
               ~select(DemoSession.organization_id).where(
                   DemoSession.organization_id == Membership.organization_id).exists())
        .distinct().cte("eligible_workspaces")
    )
    used_api = select(ApiKey.organization_id).where(
        ApiKey.last_used_at.between(since, until), ApiKey.organization_id.in_(select(eligible.c.oid)))
    used_rules = select(AuditEvent.organization_id).where(
        AuditEvent.action.in_(("automation_draft", "automation_quote", "automation_reminder", "automation_approval")),
        AuditEvent.created_at.between(since, until), AuditEvent.organization_id.in_(select(eligible.c.oid)))

    def count(statement):
        return select(func.count()).select_from(statement.distinct().subquery()).scalar_subquery()

    return db.session.execute(select(
        select(func.count()).select_from(eligible).scalar_subquery().label("eligible"),
        count(used_api).label("api"),
        count(used_api.where(ApiKey.scope == "assistant")).label("assistants"),
        count(used_rules).label("automations"),
    )).one()


def _directory():
    return select(User.id, User.name, User.email, User.created_at, User.disabled_at,
                  User.email_verified_at, User.auth_version).where(_real_user())


def _date(value):
    if value is None:
        return "No sign-in recorded"
    return utc_timestamp(value).astimezone(BUSINESS_ZONE).strftime("%d %b %Y, %H:%M")


def _recent_actions():
    # Do not expose the underlying event payload or any user-supplied action.
    events = db.session.execute(
        select(AdminEvent.action, AdminEvent.user_id, AdminEvent.created_at, User.name)
        .outerjoin(User, AdminEvent.user_id == User.id)
        .where(or_(AdminEvent.user_id.is_(None), _real_user()))
        .order_by(AdminEvent.created_at.desc(), AdminEvent.id.desc()).limit(8)
    )
    return [{"title": ACTIONS.get(event.action, "Admin action"), "date": _date(event.created_at),
             "name": event.name, "user_id": event.user_id} for event in events]


def _dashboard():
    # A name or email must never become part of a link, redirect or server access log.
    form = request.form if request.method == "POST" else {}
    query = form.get("q", "").strip()
    status = form.get("status", "all")
    filters = {
        "all": ("All accounts", None),
        "new": ("New (30 days)", User.created_at >= utcnow() - timedelta(days=30)),
        "verified": ("Verified", User.email_verified_at.is_not(None)),
        "unverified": ("Unverified", User.email_verified_at.is_(None)),
        "enabled": ("Enabled", User.disabled_at.is_(None)),
        "disabled": ("Disabled", User.disabled_at.is_not(None)),
    }
    if status not in filters or len(query) > 254 or "\0" in query:
        abort(400)
    overview = db.session.execute(select(
        func.count(User.id).label("total"),
        *(func.count(case((filters[key][1], 1))).label(key) for key in ("new", "unverified", "disabled")),
    ).where(_real_user())).one()
    statement = _directory()
    if status != "all":
        statement = statement.where(filters[status][1])
    if query:
        statement = statement.where(or_(User.name.icontains(query, autoescape=True),
                                        User.email.icontains(query, autoescape=True)))
    count = (db.session.scalar(select(func.count()).select_from(statement.subquery()))
             if query or status != "all" else overview.total)
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    requested = form.get("page", "1")
    page = min(pages, max(1, int(requested))) if requested.isdecimal() and len(requested) < 10 else 1
    offset = (page - 1) * PAGE_SIZE
    people = db.session.execute(
        statement.order_by(User.created_at.desc(), User.id.desc()).offset(offset).limit(PAGE_SIZE)
    ).all()
    ids = [person.id for person in people]
    sign_ins, memberships = {}, {}
    if ids:
        sign_ins = dict(db.session.execute(
            select(AuditEvent.actor_id, func.max(AuditEvent.created_at))
            .where(AuditEvent.actor_id.in_(ids), AuditEvent.action.in_(SIGN_INS))
            .group_by(AuditEvent.actor_id)
        ).all())
        memberships = dict(db.session.execute(
            select(Membership.user_id, func.count(Membership.organization_id))
            .where(Membership.user_id.in_(ids)).group_by(Membership.user_id)
        ).all())
    return render_template("admin/dashboard.html", overview=overview, people=people, live=snapshot(),
        invoice_today=invoice_activity_today(),
        pending_contacts=db.session.scalar(select(func.count(ContactRequest.id)).where(
            ContactRequest.created_at > utcnow() - REQUEST_TTL)),
        has_operator=bool(operator_details()),
        sign_ins=sign_ins, memberships=memberships, date_text=_date, recent=_recent_actions(),
        query=query, status=status, filters={key: name for key, (name, _) in filters.items()},
        page=page, pages=pages, count=count, offset=offset, database_size=database_size(),
        adoption=_adoption() if form.get("workspace_activity") == "show" else None)


def _usage(user_id):
    # A document has one original creator. Revisions and duplicates can also
    # record other audit actions; count the distinct new documents only.
    documents = dict(db.session.execute(
        select(Invoice.kind, func.count(Invoice.id.distinct()))
        .join(AuditEvent, and_(AuditEvent.invoice_id == Invoice.id,
                              AuditEvent.organization_id == Invoice.organization_id))
        .where(AuditEvent.actor_id == user_id, AuditEvent.action.in_(("created", "duplicated")))
        .group_by(Invoice.kind)
    ).all())
    events = db.session.execute(select(
        func.max(case((AuditEvent.action.in_(SIGN_INS), AuditEvent.created_at))).label("sign_in"),
        func.count(case((AuditEvent.action == "receipt_uploaded", 1))).label("uploads"),
        func.count(case((AuditEvent.action.in_(("sent", "marked_sent")), 1))).label("sent"),
    ).where(AuditEvent.actor_id == user_id)).one()
    return {
        "invoices": documents.get("invoice", 0), "quotes": documents.get("quote", 0),
        "uploads": events.uploads, "sent": events.sent, "sign_in": events.sign_in,
    }


def _workspaces(user_id):
    # Correlated counts use the organization indexes, without multiplying
    # invoices by memberships or pulling invoice/customer payloads into memory.
    def total(model, *conditions):
        return (select(func.count()).select_from(model)
                .where(model.organization_id == Organization.id, *conditions)
                .correlate(Organization).scalar_subquery())

    rows = db.session.execute(
        select(Organization.name, Membership.role, Membership.permissions,
               total(Invoice, Invoice.kind == "invoice").label("invoices"),
               total(Invoice, Invoice.kind == "quote").label("quotes"),
               total(Receipt).label("receipts"))
        .join(Membership, Membership.organization_id == Organization.id)
        .where(Membership.user_id == user_id)
        .order_by(Organization.name, Organization.id)
    )
    for row in rows:
        access = ""
        if row.role == "editor":
            access = ("All except payroll" if row.permissions is None else
                      ", ".join(names[0] for key, names in MODULES.items() if key in row.permissions)
                      or "No modules")
        elif row.role == "viewer":
            access = "Read and export"
        yield {"name": row.name, "role": ROLES[row.role], "access": access,
               "invoices": row.invoices, "quotes": row.quotes, "receipts": row.receipts}


def _detail(user_id):
    from .admin import is_owner_email

    user = db.session.execute(_directory().where(User.id == user_id)).first()
    if user is None:
        abort(404)
    changes = db.session.execute(
        select(AdminEvent.action, AdminEvent.created_at)
        .where(AdminEvent.user_id == user_id, AdminEvent.action.in_(("disabled", "enabled")))
        .order_by(AdminEvent.created_at.desc(), AdminEvent.id.desc()).limit(5)
    ).all()
    return render_template("admin/detail.html", user=user, protected=is_owner_email(user.email),
        workspaces=list(_workspaces(user.id)), usage=_usage(user.id), date_text=_date,
        changes=[(ACTIONS[event.action], _date(event.created_at)) for event in changes])


def _live():
    return render_template("admin/live.html", live=snapshot(), views=public_views(),
                           updated=utcnow().astimezone(BUSINESS_ZONE).strftime("%H:%M:%S"))


def register(bp, admin_required):
    bp.add_url_rule("/live", "live", admin_required(_live))
    bp.add_url_rule("/", "dashboard", admin_required(_dashboard), methods=["GET", "POST"])
    bp.add_url_rule("/users/<int:user_id>", "user_detail", admin_required(_detail))
