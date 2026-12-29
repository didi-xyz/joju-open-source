"""Workspace-only delivery operations. The browser has no equivalent bearer authority."""
from cryptography.fernet import InvalidToken
from flask import Blueprint, abort, g, jsonify, request

from . import delivery, services, webhooks
from .access import audit, require_write, scoped
from .automations import _guard
from .delivery_reports import record_bounce
from .extensions import db, limiter
from .integrations import _CUSTOMER_FIELDS, _INVOICE_FIELDS, _body_hash, _document, _only, check_amount_limit
from .lifecycle import issue_document
from .mailbox import _eligible, _summary
from .models import Invoice, Product, utcnow
from .validation import integer
from .webhook_dispatch import KEEP
from .webhook_events import Attempt, Endpoint, blocked

bp = Blueprint("workspace_delivery", __name__, url_prefix="/api")
MAIL = {"sender", "recipient", "subject", "body", "link", *delivery.COPY_FIELDS}


@bp.before_request
def workspace_only():
    if not g.get("workspace_api_key") or g.get("integration_scope") != "workspace" or blocked():
        abort(404)
    require_write(owner=True)
    _eligible()
    if request.method not in ("GET", "HEAD"):
        request.max_content_length = 65536


def _issue(data):
    if ("customer_id" in data) == ("customer" in data):
        raise ValueError("Supply either customer_id or customer.")
    profile = {k: v for k, v in data.items() if k not in MAIL}
    contact = None
    if "customer_id" in profile:
        contact = services.draft_contact(profile.pop("customer_id"), lock=True)
        profile["customer"] = {k: getattr(contact, k) for k in _CUSTOMER_FIELDS}
        profile.setdefault("currency", contact.currency)
        if "due_date" not in profile:
            profile.setdefault("terms", contact.terms)
    lines = services.resolve_products(profile.get("items"))
    ids = [row.pop("product_id", None) for row in lines]
    refs = {pk for pk in ids if pk is not None}
    if refs and scoped(Product).filter(Product.id.in_(refs), Product.archived.is_(True)).first():
        abort(404)
    profile["items"] = lines
    # The same validation and issue transition as the normal API, with catalogue IDs
    # retained as links. The caller cannot override issuer, billing or bank details.
    clean = _document(None, profile)
    if contact:
        clean["customer"]["id"] = contact.id
    for item, product_id in zip(clean["items"], ids):
        if product_id is not None:
            item["product_id"] = product_id
    invoice = services.create_draft("invoice", initial=clean)
    check_amount_limit(g.workspace_api_key, invoice.currency, invoice.total)
    issue_document(invoice)
    db.session.flush()
    return invoice


@bp.post("/invoices/send")
def send_invoice():
    nonce = request.headers.get("Idempotency-Key")
    fingerprint = delivery.fingerprint_for(nonce)
    data = _only(request.get_json(), _INVOICE_FIELDS | MAIL | {"customer", "customer_id", "items"})
    digest = _body_hash(["invoices/send", data])
    # The workspace lock serializes retries even before an invoice ID exists
    # (including SQLite). The first commit in delivery.send persists the issued
    # invoice and its unique send claim together, before any external I/O.
    _guard()
    previous = delivery.replay(fingerprint, digest)
    if previous:
        g.replayed = True
        invoice = scoped(Invoice).filter_by(id=previous.invoice_id).first_or_404()
        attempt = previous
    else:
        invoice = _issue(data)
        message = {"version": invoice.version, "link": False, **{k: data[k] for k in MAIL if k in data}}
        attempt = delivery.send(invoice.id, message, nonce, combined_digest=digest)
    prefix = "/api/sandbox" if delivery._sandbox() else "/api"
    return jsonify(invoice_id=invoice.id, number=invoice.number, version=invoice.version,
                   pdf_url=f"{prefix}/workspace/v1/invoices/{invoice.id}/pdf",
                   delivery=_summary(attempt)), 200 if previous else 201


@bp.post("/email/deliveries/<int:delivery_id>/bounces")
def bounce(delivery_id):
    data = _only(request.get_json(), {"report"})
    return jsonify(record_bounce(integer(delivery_id, "delivery", 1), data.get("report")))


def _view(hook):
    return dict(id=hook.id, host=hook.host, active=hook.active, version=hook.version,
                events=hook.events, created_at=services.as_utc(hook.created_at))


def _mutate(action, endpoint_id=None, delivery_id=None):
    with limiter.limit("10 per minute", scope="webhook-changes"):
        return _webhook_change(action, endpoint_id, delivery_id)


def _webhook_change(action, endpoint_id, delivery_id):
    allowed = {"url", "events"} if action == "create" else {"version", "events"} if action == "events" else {"version"}
    data = _only(request.get_json(), allowed)
    if allowed != set(data):
        raise ValueError("Missing webhook configuration field.")
    try:
        if action == "create":
            resource, secret, error = webhooks.create_endpoint(data["url"], data["events"])
        else:
            resource, secret, error = webhooks.change_endpoint(action, endpoint_id, data["version"],
                                                              events=data.get("events"), attempt_id=delivery_id)
    except (InvalidToken, OSError):
        abort(422, "Check the endpoint and its public HTTPS address.")
    if error:
        abort(409, "A test is already pending." if error == "pending" else "Duplicate endpoint or endpoint limit reached.")
    audit("webhook_" + action, details={"endpoint_id": resource.id, "delivery_id": delivery_id})
    db.session.flush()
    if action == "delete":
        return "", 204
    result = _view(resource)
    if secret:
        result["secret"] = secret
    return jsonify(result), 201 if action == "create" else 200, {"Cache-Control": "no-store"}


@bp.route("/webhooks", methods=["GET", "POST"])
def hooks():
    if request.method == "POST":
        return _mutate("create")
    return jsonify([_view(item) for item in scoped(Endpoint).order_by(Endpoint.id)])


@bp.route("/webhooks/<int:endpoint_id>", methods=["GET", "PATCH", "DELETE"])
def hook(endpoint_id):
    if request.method in ("GET", "HEAD"):
        return jsonify(_view(scoped(Endpoint).filter_by(id=integer(endpoint_id, "endpoint", 1)).first_or_404()))
    return _mutate("events" if request.method == "PATCH" else "delete", endpoint_id)


@bp.post("/webhooks/<int:endpoint_id>/rotate")
def rotate(endpoint_id):
    return _mutate("rotate", endpoint_id)


@bp.post("/webhooks/<int:endpoint_id>/test")
def test(endpoint_id):
    return _mutate("test", endpoint_id)


@bp.post("/webhooks/<int:endpoint_id>/deliveries/<int:delivery_id>/replay")
def replay(endpoint_id, delivery_id):
    return _mutate("replay", endpoint_id, delivery_id)


@bp.get("/webhooks/<int:endpoint_id>/deliveries")
def history(endpoint_id):
    if set(request.args) - {"limit", "after_id", "workspace"}:
        raise ValueError("Unknown webhook history filter.")
    endpoint_id = integer(endpoint_id, "endpoint", 1)
    scoped(Endpoint).filter_by(id=endpoint_id).first_or_404()
    after = integer(request.args.get("after_id", 0), "after_id")
    limit = integer(request.args.get("limit", 50), "limit", 1, 100)
    rows = (scoped(Attempt).filter_by(endpoint_id=endpoint_id)
            .filter(Attempt.id > after, Attempt.created_at >= utcnow() - KEEP)
            .order_by(Attempt.id).limit(limit + 1).all())
    return jsonify(items=[
        dict(id=item.id, event_id=item.event_id, event_type=item.event_type, created_at=services.as_utc(item.created_at),
             status=item.status, attempts=item.attempts, replays=item.replays, last_code=item.last_code,
             delivered_at=services.as_utc(item.delivered_at) if item.delivered_at else None,
             next_at=services.as_utc(item.next_at) if item.next_at else None)
        for item in rows[:limit]], next_after_id=rows[limit - 1].id if len(rows) > limit else None)
