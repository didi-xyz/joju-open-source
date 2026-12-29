"""Company-scoped automation reads and proposals. Only a signed-in owner can approve."""

from datetime import timedelta

from flask import Blueprint, abort, g, jsonify, request
from flask_login import login_required
from sqlalchemy import and_

from . import reminders
from .access import audit, org_id, require_write, scoped
from .assistant_records import records
from .extensions import csrf, db, limiter
from .finance import money
from .i18n import business_today
from .integrations import (
    ApiKey,
    _bearer_only,
    _body_hash,
    _document,
    _idempotency_hash,
    _only,
    active_key,
    check_amount_limit,
    require_permission,
)
from .models import Customer, Invoice, Organization, Payment, Product, TenantRecord, utc_timestamp, utcnow
from .services import (
    apply_document,
    catalog_record,
    clean_document,
    conversion_key,
    create_draft,
    get_profile,
    summary,
)
from .validation import CUSTOMER, PRODUCT, choice, fields, integer, iso_date, object_data, text

bp = Blueprint("assistant", __name__)
ACTIONS = {
    "invoice": "invoice_drafts",
    "quote": "quote_drafts",
    "reminder": "reminder_drafts",
    "customer": "customer_drafts",
    "product": "product_drafts",
    "convert_quote": "invoice_drafts",
    "payment": "payment_drafts",
}
LIFETIME = timedelta(days=14)


class Proposal(TenantRecord, db.Model):
    __tablename__ = "assistant_requests"
    key_id = db.Column(db.ForeignKey("api_keys.id"), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    body_hash = db.Column(db.String(64), nullable=False)
    action = db.Column(db.String(24), nullable=False)
    payload = db.Column(db.JSON(none_as_null=True))
    state = db.Column(db.String(16), nullable=False, default="pending")
    result_id = db.Column(db.Integer)
    __table_args__ = (
        db.UniqueConstraint("key_id", "request_hash"),
        db.Index("ix_assistant_pending", "organization_id", "state", "id"),
    )


@bp.get("/api/v1/assistant")
@limiter.limit("60 per minute")
@_bearer_only(scope="assistant")
def grants(key):
    return jsonify(
        permissions=key.permissions,
        max_amount=key.max_amount,
        currency=key.limit_currency,
        review_required=True,
    )


@bp.get("/api/v1/assistant/records/<resource>")
@limiter.limit("120 per minute")
@_bearer_only(scope="assistant")
def search(key, resource):
    return jsonify(records(key, resource))


def _source(key, action, data, *, lock):
    kind = "quote" if action == "convert_quote" else "invoice"
    require_permission(key, kind + "s")
    if kind == "quote":
        require_permission(key, "invoices")
    if action == "payment":
        require_permission(key, "payments")
    query = scoped(Invoice).filter_by(
        kind=kind, id=integer(data.get("id"), "id", 1), filing="active", state="issued"
    )
    row = (query.with_for_update() if lock else query).first_or_404()
    if integer(data.get("version"), "version", 1) != row.version:
        abort(409, "The document changed. Review the latest version.")
    if kind == "quote":
        if (
            row.options.get("quote_decision") != "accepted"
            or scoped(Invoice).filter_by(kind="invoice", client_id=conversion_key(row.id)).first()
        ):
            abort(409, "Only accepted, unbilled quotes can be converted.")
    elif action == "reminder":
        previous = reminders.letters(row).filter_by(level=row.reminder_count).first()
        if (
            not row.balance
            or row.due_date >= business_today()
            or row.reminder_count >= 3
            or previous
            and previous.due_date >= business_today()
        ):
            abort(409, "This invoice is not due for a reminder.")
    elif scoped(Payment).filter_by(reference=data["reference"]).first():
        abort(409, "This payment reference is already recorded. Check payment history.")
    return row


def _prepare(key, action, data):
    require_permission(key, ACTIONS[action])
    if action == "payment":
        data = _only(data, {"id", "version", "method", "reference", "date", "currency", "amount"}).copy()
        data["reference"] = text(data.get("reference"), "reference", required=True)
        data["method"] = text(data.get("method"), "method", maximum=80, required=True)
        row = _source(key, action, data, lock=False)
        if data.get("currency") != row.currency or iso_date(data.get("date"), "payment") > business_today():
            raise ValueError("Check payment currency and date.")
        amount = money(data.get("amount"), row.currency)
        if not 0 < amount <= row.balance:
            raise ValueError("The payment must be positive and within the outstanding balance.")
        check_amount_limit(key, row.currency, amount)
        return {
            **data,
            "name": (row.customer or {}).get("name", ""),
            "amount": str(amount),
            "number": row.number,
            "balance": str(row.balance),
        }
    if action in ("convert_quote", "reminder"):
        _only(data, {"id", "version"})
        row = _source(key, action, data, lock=False)
        value = summary(row, compact=True)
        result = {
            "name": (row.customer or {}).get("name", ""),
            "id": row.id,
            "number": row.number,
            "version": row.version,
            "currency": row.currency,
            "amount": value["totals"]["balance"],
        }
        if action == "reminder":
            letter = reminders.listing(row)["defaults"][row.reminder_count]
            result.update(letter, fee="0")
        check_amount_limit(key, row.currency, result["amount"])
        return result
    if action in ("customer", "product"):
        schema = CUSTOMER if action == "customer" else PRODUCT
        _only(data, set(schema))
        if action == "customer":
            profile = get_profile()
            data = {"country": profile["country"], "currency": profile["currency"], **data}
        elif data.get("price") in ("", None):
            raise ValueError("A product needs a price.")
        values = fields(data, schema, required=True)
        if action == "product":
            check_amount_limit(key, get_profile()["currency"], values["price"])
            if not {"tax", "taxes"} & data.keys():
                values.pop("tax")
                values.pop("taxes")
        return values

    _only(
        data,
        {
            "customer",
            "customer_id",
            "items",
            "currency",
            "terms",
            "language",
            "reference",
            "issue_date",
            "due_date",
            "notes",
            "tax_inclusive",
        },
    )
    if not isinstance(data.get("items"), list) or len(data["items"]) > 100:
        raise ValueError("Provide 1–100 invoice lines.")
    customer_id = None
    if "customer_id" in data:
        require_permission(key, "customers")
        if "customer" in data:
            raise ValueError("Provide a customer or a customer_id, never both.")
        data = data.copy()
        customer_id = integer(data.pop("customer_id"), "customer", 1)
        contact = scoped(Customer).filter_by(id=customer_id, archived=False).first_or_404()
        data["customer"] = {
            k: v for k, v in catalog_record(contact).items() if k not in ("id", "currency", "terms")
        }
        data.setdefault("currency", contact.currency)
        if action == "invoice" and "due_date" not in data:
            data.setdefault("terms", contact.terms)
    doc = clean_document(_document(None, data, kind=action))
    if customer_id:
        doc["customer"]["id"] = customer_id
    check_amount_limit(key, doc["currency"], doc["totals"]["total"])
    # Do not copy company defaults, bank details or logos into the external preview.
    return {
        k: doc[k]
        for k in (
            "customer",
            "items",
            "currency",
            "terms",
            "language",
            "reference",
            "issue_date",
            "due_date",
            "totals",
            "tax_inclusive",
        )
    } | {"notes": data.get("notes", "") or ""}


def _payload(body):
    body = _only(body, {"action", "data"})
    return choice(body.get("action"), ACTIONS, "action"), object_data(body.get("data"))


@bp.post("/api/v1/assistant/preview")
@csrf.exempt
@limiter.limit("60 per minute")
@_bearer_only(scope="assistant")
def preview(key):
    action, data = _payload(request.get_json())
    return jsonify(action=action, preview=_prepare(key, action, data), saved=False)


def _status(row):
    state = row.state
    if state == "pending" and utc_timestamp(row.created_at) + LIFETIME <= utcnow():
        state = "expired"
    return {"id": row.id, "action": row.action, "state": state, "result_id": row.result_id}


@bp.post("/api/v1/assistant/requests")
@csrf.exempt
@limiter.limit("30 per minute")
@_bearer_only(scope="assistant")
def submit(key):
    result, code = create_proposal(key, _idempotency_hash(), request.get_json())
    return jsonify(result), code


def create_proposal(key, token, body):
    action, data = _payload(body)
    digest = _body_hash([action, data])
    existing = scoped(Proposal).filter_by(key_id=key.id, request_hash=token).first()
    if existing:
        if existing.body_hash != digest:
            abort(409, "That request ID has already been used.")
        return _status(existing), 200
    if (
        scoped(Proposal)
        .filter_by(key_id=key.id, state="pending")
        .filter(Proposal.created_at > utcnow() - LIFETIME)
        .count()
        >= 100
    ):
        abort(409, "Review pending proposals before submitting more.")
    value = _prepare(key, action, data)
    row = Proposal(
        organization_id=key.organization_id,
        key_id=key.id,
        action=action,
        payload=value,
        request_hash=token,
        body_hash=digest,
    )
    db.session.add(row)
    db.session.flush()
    audit("assistant_proposed", details={"proposal": row.id, "operation": action})
    return _status(row), 201


@bp.get("/api/v1/assistant/requests/<int:request_id>")
@limiter.limit("120 per minute")
@_bearer_only(scope="assistant")
def status(key, request_id):
    row = scoped(Proposal).filter_by(id=integer(request_id, "id", 1), key_id=key.id).first_or_404()
    return jsonify(_status(row))


@bp.app_context_processor
def review_context():
    if request.endpoint == "pages.dashboard" and not g.get("public_demo"):
        from .access import membership

        if membership().role == "owner":
            count = (
                scoped(Proposal)
                .filter_by(state="pending")
                .filter(Proposal.created_at > utcnow() - LIFETIME)
                .count()
            )
            return {"review_count": count}
    if request.endpoint != "automations.inbox" or g.get("public_demo"):
        return {}
    rows = (
        scoped(Proposal)
        .filter_by(state="pending")
        .join(ApiKey, and_(Proposal.key_id == ApiKey.id, ApiKey.organization_id == org_id()))
        .add_columns(ApiKey.name)
        .order_by(Proposal.id)
        .limit(25)
        .all()
    )
    return {"pending_proposals": [(row, name, _status(row)["state"] == "expired") for row, name in rows]}


def _approve(key, row):
    from .api import save_catalog_entry

    action, data = row.action, row.payload
    require_permission(key, ACTIONS[action])
    if action in ("invoice", "quote"):
        contact_id = data["customer"].get("id")
        if contact_id:
            require_permission(key, "customers")
            contact = (
                scoped(Customer).filter_by(id=contact_id, archived=False).with_for_update().first_or_404()
            )
            current = catalog_record(contact)
            if any(
                current[field] != data["customer"].get(field)
                for field in CUSTOMER.keys() - {"terms", "currency"}
            ):
                abort(409, "Customer details changed. Submit a fresh request.")
        document = create_draft(action)
        from .services import serialize_invoice

        apply_document(document, {**serialize_invoice(document), **data})
        check_amount_limit(key, document.currency, document.total)
        if document.total != money(data["totals"]["total"], document.currency):
            abort(409, "The preview changed. Submit a fresh request.")
        return document.id, document
    if action in ("customer", "product"):
        if action == "product":
            check_amount_limit(key, get_profile()["currency"], data["price"])
        model, schema = (Customer, CUSTOMER) if action == "customer" else (Product, PRODUCT)
        record = save_catalog_entry(action, model, schema, data)
        return record.id, None
    if action == "payment":
        from .payment_service import register_payment

        source = _source(key, action, data, lock=True)
        check_amount_limit(key, source.currency, data["amount"])
        payment = register_payment(source, data)
        db.session.flush()
        return payment.id, source
    source = _source(key, action, data, lock=True)
    check_amount_limit(key, source.currency, source.balance)
    if action == "convert_quote":
        document = create_draft("invoice", client_id=conversion_key(source.id), source=source)
        check_amount_limit(key, document.currency, document.total)
        return document.id, document
    if data["due_date"] <= business_today().isoformat():
        abort(409, "The proposed deadline has passed. Prepare a fresh reminder.")
    letter = reminders.create(source, {k: data[k] for k in ("version", "body", "level", "due_date", "fee")})
    return letter.id, source


@bp.post("/automations/requests/<int:request_id>")
@login_required
def decide(request_id):
    from .automations import _navigate

    require_write(owner=True)
    if request.args.get("workspace") != str(org_id()):
        abort(409)
    decision = choice(request.form.get("decision"), ("approve", "reject"), "decision")
    # Take the same company lock as pause before checking the request and credential.
    # FOR NO KEY UPDATE lets unrelated foreign key checks finish on PostgreSQL.
    if decision == "approve":
        Organization.query.filter_by(id=org_id()).with_for_update(key_share=True).one()
    row = scoped(Proposal).filter_by(id=integer(request_id, "id", 1)).with_for_update().first_or_404()
    if row.state != "pending":
        abort(409, "This request was already reviewed.")
    document = None
    if decision == "approve":
        key = scoped(ApiKey).filter_by(id=row.key_id).with_for_update().first_or_404()
        if not active_key(key) or _status(row)["state"] != "pending":
            abort(409, "This connection or request is inactive.")
        row.result_id, document = _approve(key, row)
        row.state = "approved"
    else:
        row.state = "rejected"
    row.payload = None
    audit(
        "automation_approval" if decision == "approve" else "automation_rejected",
        invoice=document,
        details={
            "api_key_id": row.key_id,
            "proposal": row.id,
            "operation": row.action,
            "result": row.result_id,
        },
    )
    db.session.commit()
    if document:
        suffix = "/edit" if document.state == "draft" else ""
        return _navigate(f"/invoices/{document.id}{suffix}?workspace={org_id()}")
    return _navigate(f"/automations?workspace={org_id()}#requests")
