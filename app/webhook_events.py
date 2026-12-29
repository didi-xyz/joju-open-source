"""Transactional webhooks shared by the editor, API, bank imports and scheduled jobs."""

import json
from uuid import uuid4

from flask import current_app, g, has_app_context
from sqlalchemy import event, inspect

from .extensions import db
from .models import (
    AuditEvent,
    Invoice,
    InvoiceReminder,
    Membership,
    Payment,
    User,
    utcnow,
)

DOCUMENT = ("created", "issued", "sent", "cancelled", "archived", "restored", "trashed")
GROUPS = {
    "invoice": DOCUMENT + ("paid", "reminder_created"),
    "quote": DOCUMENT + ("accepted", "declined", "awaiting"),
    "payment": ("recorded", "reversed"),
    "expense": ("created", "updated", "stopped"),
    "customer": ("created", "updated", "archived", "restored"),
    "product": ("created", "updated", "archived", "restored"),
    "email": ("failed", "unknown", "bounced"),
    "credit_note": ("issued",),
    "refund": ("recorded",),
}
EVENTS = {f"{group}.{name}" for group, names in GROUPS.items() for name in names}
TEST = "webhook.test"


class Endpoint(db.Model):
    __tablename__ = "webhook_endpoints"
    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    created_by = db.Column(db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    api_key_id = db.Column(db.ForeignKey("api_keys.id", ondelete="CASCADE"))
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    host = db.Column(db.String(253), nullable=False)
    url_digest = db.Column(db.String(64), nullable=False)
    credential = db.Column(db.Text, nullable=False)
    events = db.Column(db.JSON, nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=False)
    version = db.Column(db.Integer, nullable=False)
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.UniqueConstraint("organization_id", "url_digest"),
                      db.UniqueConstraint("organization_id", "id"))


class Attempt(db.Model):
    __tablename__ = "webhook_deliveries"
    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(db.Integer, nullable=False)
    endpoint_id = db.Column(db.Integer, nullable=False)
    event_id = db.Column(db.String(36), nullable=False)
    event_type = db.Column(db.String(32), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    payload = db.deferred(db.Column(db.Text, nullable=False))
    status = db.Column(db.String(12), nullable=False, default="pending")
    attempts = db.Column(db.Integer, nullable=False, default=0)
    replays = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    next_at = db.Column(db.DateTime(timezone=True))
    last_code = db.Column(db.Integer)
    delivered_at = db.Column(db.DateTime(timezone=True))
    claim = db.Column(db.String(32))
    __table_args__ = (
        db.ForeignKeyConstraint(["organization_id", "endpoint_id"],
                                ["webhook_endpoints.organization_id", "webhook_endpoints.id"], ondelete="CASCADE"),
        db.UniqueConstraint("organization_id", "endpoint_id", "event_id"),
        db.Index(None, "next_at", "id"),
        db.Index(None, "created_at"),
    )


def blocked():
    return current_app.config.get("SANDBOX") or g.get("sandbox") or g.get("public_demo")


def owner_authorized():
    """Recheck the owner and the originating connection at enqueue and delivery."""
    from .auth import DEMO_CREDENTIALS
    from .demo import DemoSession
    from .integrations import ApiKey
    from .partner_oauth import Client, Grant

    # A refresh replaces the access token, not the underlying 90-day grant.
    # A missing grant, revoked client or deleted developer must fail closed.
    partner_active = db.exists().where(
        Grant.key_id == ApiKey.id, Grant.organization_id == ApiKey.organization_id,
        Grant.client == Client.identifier, Client.revoked_at.is_(None),
    )
    connection_active = db.exists().where(
        ApiKey.id == Endpoint.api_key_id, ApiKey.organization_id == Endpoint.organization_id,
        ApiKey.created_by == Endpoint.created_by, ApiKey.revoked_at.is_(None),
        db.or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > utcnow()),
        db.or_(~ApiKey.prefix.startswith("oauth_", autoescape=True), partner_active),
    )

    return db.and_(
        db.or_(Endpoint.api_key_id.is_(None), connection_active),
        ~db.exists().where(DemoSession.organization_id == Endpoint.organization_id),
        db.exists().where(
            Membership.organization_id == Endpoint.organization_id,
            Membership.user_id == Endpoint.created_by,
            Membership.role == "owner",
            User.id == Membership.user_id, User.disabled_at.is_(None),
            User.email_verified_at.is_not(None), ~User.email.in_(DEMO_CREDENTIALS),
        ),
    )


def envelope(oid, name, data):
    now = utcnow()
    event_id = "evt_" + uuid4().hex
    body = {"id": event_id, "type": name, "timestamp": now.isoformat().replace("+00:00", "Z"),
            "workspace_id": oid, "data": data}
    return dict(organization_id=oid, event_id=event_id, event_type=name, created_at=now,
                next_at=now, payload=json.dumps(body, separators=(",", ":")))


def _changes(session):
    for row in session.new:
        if isinstance(row, Invoice):
            yield row.organization_id, row.kind + ".created", {"id": row.id}
            if row.state == "issued":
                yield row.organization_id, row.kind + ".issued", {"id": row.id}
        elif isinstance(row, InvoiceReminder):
            yield row.organization_id, "invoice.reminder_created", {"id": row.invoice_id}
        elif isinstance(row, Payment):
            data = {"id": row.id, "invoice_id": row.invoice_id}
            if row.reverses_id:
                yield row.organization_id, "payment.reversed", {**data, "reverses_id": row.reverses_id}
            else:
                yield row.organization_id, "payment.recorded", data
                # Reading the already-associated invoice avoids lazy loads during flush.
                invoice = inspect(row).dict.get("invoice")
                if invoice is not None and invoice.balance <= 0:
                    yield row.organization_id, "invoice.paid", {"id": row.invoice_id}
        elif isinstance(row, AuditEvent):
            # The audit service already unifies online signatures, manual decisions
            # and the effective date of changes to recurring expenses.
            if row.action in ("quote_accepted", "quote_declined", "quote_awaiting", "quote_signed"):
                name = "accepted" if row.action == "quote_signed" else row.action.removeprefix("quote_")
                yield row.organization_id, "quote." + name, {"id": row.invoice_id}
            elif row.action in ("expense_added", "expense_updated", "expense_stopped"):
                name = "created" if row.action == "expense_added" else row.action.removeprefix("expense_")
                yield row.organization_id, "expense." + name, {"id": row.details["expense"]}
            elif row.action in ("customer_saved", "customer_archived", "customer_restored",
                                "product_saved", "product_archived", "product_restored"):
                # Bulk archive uses SQL and upserts may flush twice for one save.
                group, name = row.action.split("_")
                if name == "saved":
                    name = "created" if row.details.get("created") else "updated"
                yield row.organization_id, group + "." + name, {"id": row.details["id"]}
            elif row.action in ("email_failed", "email_partial", "email_unknown", "email_bounced"):
                name = "failed" if row.action == "email_partial" else row.action.removeprefix("email_")
                yield row.organization_id, "email." + name, {"id": row.details["delivery_id"],
                                                            "invoice_id": row.invoice_id}
            elif row.action in ("credit_note_issued", "refund_recorded"):
                credit = row.action == "credit_note_issued"
                yield row.organization_id, "credit_note.issued" if credit else "refund.recorded", {
                    "id": row.details["credit_id" if credit else "refund_id"], "invoice_id": row.invoice_id,
                }

    for row in session.dirty:
        if not isinstance(row, Invoice):
            continue
        attrs = inspect(row).attrs
        if attrs.state.history.has_changes() and row.state in ("issued", "cancelled"):
            yield row.organization_id, row.kind + "." + row.state, {"id": row.id}
        if attrs.filing.history.has_changes():
            suffix = {"active": "restored", "trash": "trashed", "archived": "archived"}[row.filing]
            yield row.organization_id, row.kind + "." + suffix, {"id": row.id}
        if attrs.delivery_status.history.has_changes() and row.delivery_status == "sent":
            yield row.organization_id, row.kind + ".sent", {"id": row.id}


@event.listens_for(db.session.session_factory, "after_flush")
def enqueue(session, _context):
    """IDs are assigned here. Core inserts participate in the same transaction and savepoint."""
    if not has_app_context() or g.get("public_demo"):
        return
    changes = list(_changes(session))
    if not changes:
        return
    if current_app.config.get("SANDBOX") or g.get("sandbox"):
        from .api_sandbox import simulate_webhooks
        simulate_webhooks(session, changes)
        return
    connection = session.connection()
    subscriptions = connection.execute(
        db.select(Endpoint.organization_id, Endpoint.id, Endpoint.events)
        .where(Endpoint.organization_id.in_({oid for oid, _, _ in changes}),
               Endpoint.active.is_(True), owner_authorized())
        .with_for_update(read=True)
    ).all()
    rows = []
    for oid, name, data in changes:
        targets = [eid for owner, eid, enabled in subscriptions if owner == oid and name in enabled]
        if targets:
            body = envelope(oid, name, data)
            rows.extend(dict(endpoint_id=eid, **body) for eid in targets)
    if rows:
        connection.execute(Attempt.__table__.insert(), rows)
