"""Owner-managed credentials. A key has one narrowly defined purpose."""

import hashlib
import json
import re
import secrets
from datetime import timedelta
from functools import partial, wraps
from io import BytesIO

from flask import Blueprint, abort, current_app, g, jsonify, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import UniqueConstraint, or_, update
from werkzeug.utils import secure_filename

from .access import audit, org_id, owned, require_write, scoped
from .api_examples import SNIPPETS, example_source
from .api_permissions import catalog, check_operation, validate_grants
from .extensions import csrf, db, limiter
from .finance import PRECISIONS, decimal, money
from .i18n import LANGUAGES, document_title
from .models import Invoice, Membership, TenantRecord, User, utc_timestamp, utcnow
from .rendering import render_invoice_pdf
from .services import apply_document, as_utc, create_draft, serialize_invoice
from .validation import CUSTOMER, ITEM, choice, fields, integer, iso_date, object_data, text

bp = Blueprint("integrations", __name__)
ASSISTANT_PERMISSIONS = (
    "invoices", "customers", "products", "quotes", "projects", "receipts", "expenses", "payments",
    "invoice_drafts", "quote_drafts", "reminder_drafts", "customer_drafts", "product_drafts", "payment_drafts",
)


class ApiKey(TenantRecord, db.Model):
    __tablename__ = "api_keys"
    created_by = db.Column(db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(80), nullable=False)
    prefix = db.Column(db.String(20), nullable=False)
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    can_issue = db.Column(db.Boolean, nullable=False, default=False)
    can_reconcile = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    scope = db.Column(db.String(16), nullable=False, default="invoices", server_default="invoices")
    can_manage = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    last_used_at = db.Column(db.DateTime(timezone=True))
    revoked_at = db.Column(db.DateTime(timezone=True))
    expires_at = db.Column(db.DateTime(timezone=True))
    permissions = db.Column(db.JSON(none_as_null=True))
    max_amount = db.Column(db.String(20))
    limit_currency = db.Column(db.String(3))
    recent_activity = db.deferred(db.Column(db.JSON(none_as_null=True)))


class ApiExpense(TenantRecord, db.Model):
    __tablename__ = "api_expenses"
    key_id = db.Column(db.ForeignKey("api_keys.id"), nullable=False)
    expense_id = db.Column(db.ForeignKey("expenses.id"), nullable=False, unique=True)
    idempotency_hash = db.Column(db.String(64), nullable=False)
    body_hash = db.Column(db.String(64), nullable=False)
    __table_args__ = (UniqueConstraint("key_id", "idempotency_hash"),)


class ApiInvoice(TenantRecord, db.Model):
    """Store only the request fingerprint and ownership relation, never the body."""
    __tablename__ = "api_invoices"
    key_id = db.Column(db.ForeignKey("api_keys.id"), nullable=False)
    invoice_id = db.Column(db.ForeignKey("invoices.id"), nullable=False, unique=True)
    idempotency_hash = db.Column(db.String(64), nullable=False)
    body_hash = db.Column(db.String(64), nullable=False)
    __table_args__ = (UniqueConstraint("key_id", "idempotency_hash"),)


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _scoped_hash(value):
    # Earlier releases only understood bank and invoice keys. They must never
    # accept a new, narrower credential as an invoice key during a rollback.
    return _hash("scoped-v1:" + value)


def _scope(key):
    # A pre-upgrade worker can still issue bank keys during a rolling deploy.
    return "bank" if key.can_reconcile and key.scope == "invoices" else key.scope


def _controlled_hash(value):
    # A release without these controls must fail closed for restricted keys.
    return _hash("controlled-v2:" + value)


def _operation_hash(value):
    # Pre-permission workers must reject restricted purpose keys on rollback.
    return _hash("operations-v3:" + value)


def _rotate(key):
    # Replace only secret material. Linked documents and replay records belong
    # to the stable key id, not to the current token hash.
    key.prefix = "joju_" + secrets.token_hex(5)
    secret = key.prefix + "_" + secrets.token_urlsafe(32)
    if key.scope == "custom" or (key.permissions is not None and key.scope != "assistant"):
        key.token_hash = _operation_hash(secret)
    elif key.expires_at or key.max_amount or key.scope in {"assistant", "receipt_upload", "workspace"}:
        key.token_hash = _controlled_hash(secret)
    elif _scope(key) in {"invoices", "bank"}:
        key.token_hash = _hash(secret)
    else:
        key.token_hash = _scoped_hash(secret)
    return secret


def require_permission(key, permission):
    if (_scope(key) != "assistant" or permission not in ASSISTANT_PERMISSIONS
            or not isinstance(key.permissions, list) or permission not in key.permissions):
        abort(403, "This connection does not have permission for this operation.")


def check_amount_limit(key, currency, amount):
    """Compare the calculated document amount, never a client-provided total."""
    if key.max_amount is not None and (
            key.limit_currency != currency or money(amount, currency) > money(key.max_amount, currency)):
        abort(403, "This transaction exceeds the key limit or uses another currency.")


def _record_activity(key, operation):
    # Store only route templates / system actions. No IDs, URLs, headers,
    # arguments, prompt content or financial data enter the activity history.
    key.recent_activity = [{"at": as_utc(utcnow()), "operation": operation},
                           *(key.recent_activity or [])[:19]]


def _expired(key):
    return key.expires_at is not None and utc_timestamp(key.expires_at) <= utcnow()


def _only(data, allowed):
    if set(object_data(data)) - allowed:
        raise ValueError("Unexpected field. Check the invoice API documentation.")
    return data


def _boolean(data, key):
    value = data.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false.")
    return value


def _metadata(key):
    return {
        "id": key.id, "name": key.name, "prefix": key.prefix, "can_issue": key.can_issue,
        "can_reconcile": key.can_reconcile, "scope": _scope(key), "can_manage": key.can_manage,
        "created_at": as_utc(key.created_at),
        "last_used_at": as_utc(key.last_used_at) if key.last_used_at else None,
        "revoked_at": as_utc(key.revoked_at) if key.revoked_at else None,
        "expires_at": as_utc(key.expires_at) if key.expires_at else None,
        "expired": _expired(key), "permissions": key.permissions or [],
        "max_amount": key.max_amount, "limit_currency": key.limit_currency,
    }


def _list_keys():
    return [_metadata(key) for key in scoped(ApiKey).order_by(ApiKey.id.desc())]


@bp.before_app_request
def api_download():
    """Preserve public download URLs without exposing a raw connector to another site."""
    if request.endpoint != "static" or request.method not in {"GET", "HEAD"}:
        return
    filename = request.view_args["filename"]
    if not filename.startswith("api/") or filename == "api/camt-example.xml":
        return
    content = example_source(filename[4:]).encode("utf-8")
    response = send_file(BytesIO(content), download_name=filename.rsplit("/", 1)[-1],
                         as_attachment=True, conditional=False, etag=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/api-docs")
def docs():
    """Public examples require no account or credentials."""
    from .webhook_events import GROUPS
    return render_template("api_docs.html", webhook_groups={**GROUPS, "webhook": ("test",)}, examples={
        name: example_source(filename).strip() for name, filename in SNIPPETS.items()
    })


@bp.get("/settings/api")
@login_required
def settings():
    require_write(owner=True)
    from .automations import automations_paused
    return render_template("integrations.html", keys=_list_keys(), paused=automations_paused(org_id()),
                           operations=sorted(catalog().values(), key=lambda op: (op["path"], op["method"])),
                           currencies=list(PRECISIONS))


@bp.get("/api/settings/keys")
@login_required
def list_keys():
    require_write(owner=True)
    return jsonify(_list_keys())


@bp.post("/api/settings/keys")
@login_required
@limiter.limit("10 per minute")
def create_key():
    require_write(owner=True)
    data = _only(request.get_json(), {"name", "can_issue", "can_reconcile", "scope", "can_manage", "full_access",
                                     "expires_in_days", "permissions", "max_amount", "limit_currency"})
    bank = _boolean(data, "can_reconcile")
    scope = choice(data.get("scope", "bank" if bank else "invoices"),
                   ("bank", "expenses", "reports", "payroll", "invoices", "assistant", "receipt_upload", "workspace", "custom"), "scope")
    if (scope == "workspace") != _boolean(data, "full_access"):
        abort(422, "Explicit approval is required for a full workspace key.")
    if scope in {"workspace", "custom"} and "expires_in_days" not in data:
        abort(422, "Choose an expiry for workspace access.")
    if ("can_reconcile" in data and bank != (scope == "bank")
            or scope != "invoices" and (_boolean(data, "can_issue") or _boolean(data, "can_manage"))):
        abort(422, "Use a separate key for each integration.")
    if scope == "payroll":
        from .services import get_profile
        if get_profile().get("country") != "CH":
            abort(422, "Payslips require a Swiss company.")
    name = text(data.get("name"), "name", required=True, maximum=80)
    key = ApiKey(
        organization_id=org_id(), created_by=current_user.id, name=name,
        can_issue=_boolean(data, "can_issue"),
        can_reconcile=scope == "bank", scope=scope, can_manage=_boolean(data, "can_manage"),
    )
    if scope == "assistant":
        grants = data.get("permissions")
        if (not isinstance(grants, list) or not grants or len(grants) > len(ASSISTANT_PERMISSIONS)
                or any(value not in ASSISTANT_PERMISSIONS for value in grants) or len(grants) != len(set(grants))):
            abort(422, "Select valid permissions for this assistant.")
        if "reminder_drafts" in grants and "invoices" not in grants:
            abort(422, "Reminder requests require invoice access.")
        if "payment_drafts" in grants and not {"invoices", "payments"}.issubset(grants):
            abort(422, "Payment requests require invoice and payment access.")
        key.permissions = grants
    elif scope == "custom" or "permissions" in data:
        key.permissions = validate_grants(scope, data.get("permissions"))
    if "expires_in_days" in data:
        key.expires_at = utcnow() + timedelta(days=integer(data["expires_in_days"], "expiry", 1, 365))
    if "max_amount" in data or "limit_currency" in data:
        limited_actions = {"invoice_drafts", "quote_drafts", "reminder_drafts", "product_drafts", "payment_drafts"}
        if scope not in {"invoices", "expenses"} and not (
                scope == "assistant" and limited_actions.intersection(key.permissions)):
            abort(422, "This key does not support an amount limit.")
        key.limit_currency = choice(data.get("limit_currency"), PRECISIONS, "limit currency")
        limit = money(data.get("max_amount"), key.limit_currency)
        if limit <= 0:
            abort(422, "Enter a positive amount limit.")
        key.max_amount = format(limit, f".{PRECISIONS[key.limit_currency]}f")
    secret = _rotate(key)
    _record_activity(key, "created")
    db.session.add(key)
    db.session.flush()
    audit("api_key_created", details={"api_key_id": key.id, "can_issue": key.can_issue,
                                      "can_reconcile": key.can_reconcile, "scope": scope,
                                      "can_manage": key.can_manage, "permissions": key.permissions,
                                      "expires_at": as_utc(key.expires_at) if key.expires_at else None,
                                      "limit_currency": key.limit_currency, "max_amount": key.max_amount})
    db.session.commit()
    return jsonify(key=_metadata(key), secret=secret), 201


@bp.delete("/api/settings/keys/<int:key_id>")
@login_required
def revoke_key(key_id):
    require_write(owner=True)
    key = scoped(ApiKey).filter_by(id=key_id).with_for_update().first_or_404()
    if not key.revoked_at:
        key.revoked_at = utcnow()
        _record_activity(key, "revoked")
        audit("api_key_revoked", details={"api_key_id": key.id})
        db.session.commit()
    return jsonify(_metadata(key))


@bp.get("/api/settings/keys/<int:key_id>/activity")
@login_required
def key_activity(key_id):
    require_write(owner=True)
    return jsonify(owned(ApiKey, key_id).recent_activity or [])


@bp.post("/api/settings/keys/<int:key_id>/rotate")
@login_required
@limiter.limit("10 per minute")
def rotate_key(key_id):
    require_write(owner=True)
    data = _only(request.get_json(), {"prefix", "expires_in_days"})
    key = scoped(ApiKey).filter_by(id=key_id).with_for_update().first_or_404()
    if key.prefix.startswith("oauth_"):
        abort(409, "Reconnect the application through OAuth.")
    if key.revoked_at or data.get("prefix") != key.prefix:
        abort(409, "This key changed or was revoked. Refresh and try again.")
    if "expires_in_days" in data:
        key.expires_at = utcnow() + timedelta(days=integer(data["expires_in_days"], "expiry", 1, 365))
    if _expired(key):
        abort(422, "Choose a new expiry to renew this connection.")
    secret = _rotate(key)
    _record_activity(key, "rotated")
    audit("api_key_rotated", details={"api_key_id": key.id,
                                     "expires_at": as_utc(key.expires_at) if key.expires_at else None})
    db.session.commit()
    return jsonify(key=_metadata(key), secret=secret)


def _key_owner(key):
    from .auth import reserved_address

    if not key or key.revoked_at is not None or _expired(key):
        return None
    member = Membership.query.filter_by(
        organization_id=key.organization_id, user_id=key.created_by, role="owner",
    ).populate_existing().first()
    creator = db.session.get(User, member.user_id, populate_existing=True) if member else None
    if (not creator or creator.disabled_at is not None or not creator.email_verified_at
            or creator.email.endswith("@demo.joju.invalid")
            or (current_app.config["PRODUCTION"] and reserved_address(creator.email))):
        return None
    return member


def active_key(key):
    """Check the originating connection again when a human approves queued work."""
    from .automations import automations_paused

    return _key_owner(key) is not None and not automations_paused(key.organization_id)


def authenticate_key(*, bank=False, scope="invoices"):
    """Authenticate independently of any Flask-Login cookie or selected workspace."""
    from .automations import automations_paused

    match = re.fullmatch(r"(?i:Bearer) (joju_[a-f0-9]{10}_[A-Za-z0-9_-]{43})",
                         request.headers.get("Authorization", ""))
    key = None
    oauth = re.fullmatch(r"(?i:Bearer) (joat_[A-Za-z0-9_-]{43})", request.headers.get("Authorization", ""))
    if oauth:
        from .partner_oauth import bearer
        key = bearer(oauth[1], read_only=scope is None)
    elif match and scope is None:
        hashes = (_hash(match[1]), _scoped_hash(match[1]), _controlled_hash(match[1]), _operation_hash(match[1]))
        key = ApiKey.query.filter(ApiKey.token_hash.in_(hashes)).first()
    elif match:
        # The first write locks the key for this transaction. Concurrent requests
        # using the same idempotency key cannot allocate a second invoice number.
        now = utcnow()
        hashes = (_hash(match[1]), _scoped_hash(match[1]), _controlled_hash(match[1]), _operation_hash(match[1]))
        key = db.session.scalar(
            update(ApiKey)
            .where(ApiKey.token_hash.in_(hashes), ApiKey.revoked_at.is_(None),
                   or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now))
            .values(last_used_at=now)
            .returning(ApiKey)
            .execution_options(populate_existing=True)
        )
    member = _key_owner(key)
    if member is None:
        db.session.rollback()
        response = jsonify(error="A valid API key is required.")
        response.status_code = 401
        response.headers["WWW-Authenticate"] = "Bearer"
        abort(response)
    if scope is None:
        if automations_paused(key.organization_id):
            abort(403, "The company has paused automations and API access.")
        return key
    required = "bank" if bank else scope
    custom = required == "workspace" and _scope(key) == "custom"
    if key.can_reconcile != bank or (not custom and _scope(key) != required):
        abort(403, "This API key does not have permission for this operation.")
    check_operation(key, _scope(key))
    if automations_paused(key.organization_id):
        abort(403, "The company has paused automations and API access.")
    g.integration_scope = required
    g.integration_membership = member
    g.integration_key_id = key.id
    g.integration_permissions = key.permissions or []
    return key


def _bearer_only(view=None, *, bank=False, scope="invoices"):
    if view is None:
        return partial(_bearer_only, bank=bank, scope=scope)

    @wraps(view)
    def authenticated(*args, **kwargs):
        key = authenticate_key(bank=bank, scope=scope)
        response = view(key, *args, **kwargs)
        _record_activity(key, f"{request.method} {request.url_rule.rule}")
        db.session.commit()
        return response

    return authenticated


_CUSTOMER_FIELDS = set(CUSTOMER) - {"currency", "terms"}
_ITEM_FIELDS = set(ITEM) - {"product_id"}
_INVOICE_FIELDS = {
    "title", "reference", "issue_date", "due_date", "terms", "language", "date_format",
    "currency", "tax_inclusive", "discount_type", "discount", "shipping", "notes", "conditions",
}


def _document(invoice, data, *, kind="invoice"):
    """Keep the sender, branding, numbering and bank details under owner control."""
    from .services import default_data
    result = serialize_invoice(invoice) if invoice is not None else default_data(kind)
    result.update({k: data[k] for k in _INVOICE_FIELDS if k in data})
    if "language" in data and "title" not in data:
        result["title"] = document_title(kind, choice(data["language"], LANGUAGES, "language"))
    start = iso_date(result["issue_date"], "issue")
    if "due_date" in data:
        days = (iso_date(data["due_date"], "due") - start).days
        if "terms" in data and integer(data["terms"], "terms", maximum=3650) != days:
            raise ValueError("The due date must match the specified payment terms.")
        result["terms"] = integer(days, "terms", maximum=3650)
    else:
        days = integer(result["terms"], "terms", maximum=3650)
        try:
            result["due_date"] = (start + timedelta(days=days)).isoformat()
        except OverflowError as exc:
            raise ValueError("The calculated due date is out of range.") from exc
    customer = _only(data.get("customer"), _CUSTOMER_FIELDS)
    result["customer"] = fields(
        {"country": result["business"]["country"], **customer, "currency": result["currency"],
         "terms": result["terms"]}, CUSTOMER, required=True,
    )
    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ValueError("Provide between 1 and 1,000 items.")
    for item in items:
        _only(item, _ITEM_FIELDS)
        text(item.get("name"), "item name", required=True)
        if item.get("price") in (None, "") or decimal(item.get("quantity", "1")) <= 0:
            raise ValueError("Every item needs a price and a positive quantity.")
    result["items"] = items
    return result


def _linked_invoice(invoice_id, *, lock=False):
    query = scoped(Invoice).join(ApiInvoice, ApiInvoice.invoice_id == Invoice.id).filter(
        Invoice.id == integer(invoice_id, "invoice", 1), Invoice.kind == "invoice",
        ApiInvoice.organization_id == org_id(), ApiInvoice.key_id == g.integration_key_id,
    )
    return (query.with_for_update(of=Invoice) if lock else query).first_or_404()


def _response(invoice):
    doc = serialize_invoice(invoice)
    fields = _INVOICE_FIELDS | {
        "id", "number", "state", "status", "totals", "version", "reminder_count", "payment_reference",
        "payment_state", "is_overdue",
    }
    return {
        **{k: doc[k] for k in fields if k in doc}, "filing": invoice.filing,
        "customer": {k: v for k, v in (doc["customer"] or {}).items() if k in _CUSTOMER_FIELDS},
        "items": [{k: item[k] for k in _ITEM_FIELDS} for item in doc["items"]],
        "pdf_url": url_for("integrations.pdf", invoice_id=invoice.id),
        "reminders_url": url_for("integrations.reminders", invoice_id=invoice.id),
    }


def _idempotency_hash():
    token = request.headers.get("Idempotency-Key", "")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", token):
        raise ValueError("Provide a unique Idempotency-Key header (1–128 letters, digits or . _ : -).")
    return _hash(token)


def _body_hash(data):
    return _hash(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False))


@bp.post("/api/v1/invoices")
@csrf.exempt
@limiter.limit("60 per minute")
@_bearer_only
def create_invoice(key):
    from .lifecycle import issue_document

    request_hash = _idempotency_hash()
    data = _only(request.get_json(), _INVOICE_FIELDS | {"issue", "customer", "items"})
    issuing = _boolean(data, "issue")
    if issuing and not key.can_issue:
        abort(403, "This key can only create drafts.")
    body_hash = _body_hash(data)
    previous = scoped(ApiInvoice).filter_by(key_id=key.id, idempotency_hash=request_hash).first()
    if previous:
        if previous.body_hash != body_hash:
            abort(409, "Idempotency-Key already used for a different request.")
        return jsonify(_response(_linked_invoice(previous.invoice_id))), 200

    invoice = create_draft("invoice")
    apply_document(invoice, _document(invoice, data))
    check_amount_limit(key, invoice.currency, invoice.total)
    if issuing:
        issue_document(invoice)
    db.session.add(ApiInvoice(
        key_id=key.id, organization_id=key.organization_id, invoice_id=invoice.id,
        idempotency_hash=request_hash, body_hash=body_hash,
    ))
    db.session.flush()
    path = url_for("integrations.retrieve", invoice_id=invoice.id)
    return jsonify(_response(invoice)), 201, {"Location": path}


@bp.get("/api/v1/invoices/<int:invoice_id>")
@limiter.limit("120 per minute")
@_bearer_only
def retrieve(key, invoice_id):
    return jsonify(_response(_linked_invoice(invoice_id)))


@bp.get("/api/v1/invoices/<int:invoice_id>/pdf")
@limiter.limit("30 per minute")
@_bearer_only
def pdf(key, invoice_id):
    invoice = _linked_invoice(invoice_id)
    content = render_invoice_pdf(invoice)
    filename = (secure_filename(invoice.number) or "invoice") + ".pdf"
    return send_file(BytesIO(content), mimetype="application/pdf", as_attachment=True,
                     download_name=filename, conditional=False)


@bp.get("/api/v1/invoices/<int:invoice_id>/reminders")
@limiter.limit("120 per minute")
@_bearer_only
def reminders(key, invoice_id):
    from .reminders import listing

    return jsonify(listing(_linked_invoice(invoice_id), "integrations.reminder_pdf"))


@bp.post("/api/v1/invoices/<int:invoice_id>/reminders")
@csrf.exempt
@limiter.limit("60 per minute")
@_bearer_only
def create_reminder(key, invoice_id):
    from .reminders import create, entry, letters

    if not key.can_issue:
        abort(403, "This key can only create drafts.")
    request_hash = _idempotency_hash()
    data = object_data(request.get_json())
    body_hash = _body_hash(data)
    invoice = _linked_invoice(invoice_id, lock=True)
    row = letters(invoice).filter_by(request_hash=request_hash).first()
    if row and row.body_hash != body_hash:
        abort(409, "Idempotency-Key already used for a different request.")
    status = 200
    if not row:
        row = create(invoice, data, request_hash=request_hash, body_hash=body_hash)
        check_amount_limit(key, invoice.currency, invoice.total_due)
        status = 201
    result = entry(invoice, row, "integrations.reminder_pdf")
    return jsonify(result), status, {"Location": result["pdf_url"]}


@bp.get("/api/v1/invoices/<int:invoice_id>/reminders/<int:reminder_id>/pdf")
@limiter.limit("30 per minute")
@_bearer_only
def reminder_pdf(key, invoice_id, reminder_id):
    from .reminders import download

    return download(_linked_invoice(invoice_id), integer(reminder_id, "reminder", 1))


@bp.post("/api/v1/invoices/<int:invoice_id>/archive", defaults={"action": "archive"})
@bp.post("/api/v1/invoices/<int:invoice_id>/restore", defaults={"action": "restore"})
@bp.delete("/api/v1/invoices/<int:invoice_id>", defaults={"action": "delete"})
@csrf.exempt
@limiter.limit("30 per minute")
@_bearer_only
def file_document(key, invoice_id, action):
    from .lifecycle import file_invoice

    if not key.can_manage:
        abort(403, "Invoice management permission required.")
    data = _only(request.get_json(), {"version"})
    integer(data.get("version"), "version", 1)
    invoice = _linked_invoice(invoice_id, lock=True)
    file_invoice(invoice, action, data)
    return jsonify(_response(invoice))


@bp.get("/api/v1/expenses")
@limiter.limit("30 per minute")
@_bearer_only(scope="expenses")
def expenses(key):
    from .expenses import monthly_expenses
    from .finance import PRECISIONS

    code = choice(request.args.get("currency"), PRECISIONS, "currency")
    period = request.args.get("month", "")
    if not re.fullmatch(r"[1-9]\d{3}-(?:0[1-9]|1[0-2])", period):
        raise ValueError("Use a calendar month in YYYY-MM format.")
    return jsonify(monthly_expenses(period, code))


@bp.post("/api/v1/expenses")
@csrf.exempt
@limiter.limit("30 per minute")
@_bearer_only(scope="expenses")
def add_expense(key):
    from .expenses import create_expense

    token = _idempotency_hash()
    data = _only(request.get_json(), {"label", "supplier", "category", "amount", "currency", "vat",
                                      "start_date", "end_date", "frequency", "note"})
    if "currency" not in data:
        raise ValueError("Currency is required.")
    body_hash = _body_hash(data)
    previous = scoped(ApiExpense).filter_by(key_id=key.id, idempotency_hash=token).first()
    if previous:
        if previous.body_hash != body_hash:
            abort(409, "Idempotency-Key already used for a different request.")
        return jsonify(id=previous.expense_id)
    expense = create_expense(data)
    check_amount_limit(key, expense["currency"], expense["amount"])
    db.session.add(ApiExpense(organization_id=org_id(), key_id=key.id, expense_id=expense["id"],
                              idempotency_hash=token, body_hash=body_hash))
    return jsonify(id=expense["id"]), 201


@bp.post("/api/v1/payroll/payslip.pdf")
@csrf.exempt
@limiter.limit("20 per minute")
@_bearer_only(scope="payroll")
def generate_salary(key):
    from .payroll import generate_payslip

    data = object_data(request.get_json())
    response = generate_payslip(data, save=False)
    audit("payslip_api_download", details={"employee_id": int(data["employee_id"])})
    return response


@bp.get("/api/v1/reports/business.<extension>")
@limiter.limit("6 per minute")
@_bearer_only(scope="reports")
def report(key, extension):
    from .reports import business_download

    if set(request.args) != {"start", "end", "currency"} or request.args.get("currency") == "all":
        raise ValueError("Provide start, end and one currency.")
    return business_download(extension)
