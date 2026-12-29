"""Temporary developer workspaces. Neither cookies nor production API keys are used.

Every call gets its own Flask app context, SQLAlchemy engine and in-memory
SQLite database. Only an encrypted, expiring snapshot survives a request.
The inner context has no production configuration, network clients or tasks.
"""
import hmac
import json
import inspect
import re
import secrets
import threading
import time
import zlib
from contextlib import contextmanager
from decimal import Decimal

from cryptography.fernet import Fernet, InvalidToken
from flask import Blueprint, Flask, abort, current_app, g, jsonify, request
from redis import Redis, RedisError
from sqlalchemy.pool import StaticPool

from .extensions import csrf, db, limiter
from .i18n import business_today
from .integrations import ApiInvoice, ApiKey, _document, _hash
from .models import Membership, User
from .services import apply_document, create_draft, new_business

bp = Blueprint("api_sandbox", __name__, url_prefix="/api/sandbox")
csrf.exempt(bp)
TTL = 1800
MAX_SIZE = 256 * 1024
# Only these handlers may run. No arbitrary method forwarding, files, secrets,
# e-mail submission, public links, jobs, webhooks, OCR or account administration.
PUBLIC = frozenset(("create_invoice", "retrieve", "pdf", "reminders", "create_reminder",
                    "reminder_pdf", "file_document", "expenses", "add_expense"))
WORKSPACE = frozenset((
    "api.invoices", "api.new_invoice", "api.single_invoice", "api.issue", "api.cancel", "api.duplicate",
    "credit_notes.listing", "credit_notes.preview", "credit_notes.issue", "credit_notes.pdf", "credit_notes.refund",
    "workspace_delivery.send_invoice", "documents.invoice_pdf", "api.mark_sent", "api.import_catalog", "api.catalog", "api.restore_catalog", "api.payments", "api.add_payment",
    "api.correct_payment", "api.quote_decision", "api.reminders", "api.reminder_pdf", "api.file_document",
    "api.email_senders", "api.deliver", "api.delivery_preview", "api.email_deliveries",
    "expenses.listing", "expenses.create", "expenses.change", "expenses.schedules",
))


class Sessions:
    """Production uses the existing Redis service. Local test instances stay independent."""
    def __init__(self, app):
        uri = app.config["RATELIMIT_STORAGE_URI"]
        self.redis = Redis.from_url(uri, socket_timeout=3, socket_connect_timeout=3) if uri.startswith(
            ("redis://", "rediss://")) else None
        self.local = {}
        self.lock = threading.Lock()
        self.secret = app.secret_key.encode() if isinstance(app.secret_key, str) else app.secret_key

    @contextmanager
    def edit(self, token, *, create=False, delete=False):
        from base64 import urlsafe_b64encode

        # The encrypted SQLite payload includes its schema. Sessions from
        # before credits and the simulated inbox must restart on this release.
        name = "joju:sandbox:v2:" + _hash(token)
        cipher = Fernet(urlsafe_b64encode(hmac.digest(self.secret, name.encode(), "sha256")))
        try:
            lock = self.redis.lock(name + ":busy", timeout=60, blocking_timeout=2) if self.redis else self.lock
            with lock:
                now = int(time.time())
                if not self.redis:
                    for item, (expiry, _) in list(self.local.items()):
                        if expiry <= now:
                            del self.local[item]
                    if create and len(self.local) >= 120:
                        abort(429, "Too many active sandboxes.")
                if create:
                    deadline, raw = now + TTL, None
                else:
                    stored = self.redis.get(name) if self.redis else self.local.get(name, (0, None))[1]
                    if not stored:
                        abort(401, "Sandbox unavailable. Start a new session.")
                    deadline, raw = cipher.decrypt(stored).split(b"\n", 1)
                    deadline = int(deadline)
                    if deadline <= now:
                        abort(401, "Sandbox expired. Start a new session.")
                state = [zlib.decompress(raw) if raw else None, deadline]
                yield state
                if delete:
                    if self.redis:
                        self.redis.delete(name)
                    else:
                        del self.local[name]
                elif state[0] is not None:
                    if len(state[0]) > 4 * 1024 * 1024:
                        abort(413, "Sandbox full. Start a new session.")
                    compressed = zlib.compress(state[0], 1)
                    if len(compressed) > MAX_SIZE:
                        abort(413, "Sandbox full. Start a new session.")
                    value = cipher.encrypt(str(deadline).encode() + b"\n" + compressed)
                    if self.redis:
                        if not lock.owned():
                            abort(409, "Retry this sandbox request.")
                        self.redis.set(name, value, exat=deadline)
                    else:
                        self.local[name] = (deadline, value)
        except InvalidToken:
            abort(401, "Sandbox unavailable.")
        except RedisError:
            abort(503, "Sandbox temporarily unavailable.")


def simulate_webhooks(session, changes):
    """Capture the actual transaction events, with the same rollback semantics."""
    if not current_app.config.get("SANDBOX") or g.get("seeding"):
        return
    from .webhook_events import envelope
    for oid, event, data in changes:
        session.connection().exec_driver_sql(
            "INSERT INTO simulation(stream, payload) VALUES (?, ?)",
            ("events", envelope(oid, event, data)["payload"]))


def simulate_email(*, recipient, **message):
    if not current_app.config.get("SANDBOX"):
        raise RuntimeError("Simulation requires an isolated session.")
    status = {"fail@example.test": "failed", "unknown@example.test": "unknown"}.get(
        recipient.lower(), "accepted")
    db.session.connection().exec_driver_sql(
        "INSERT INTO simulation(stream, payload) VALUES (?, ?)",
        ("inbox", json.dumps(dict(recipient=recipient, status=status, **message))))
    return status


def _seed():
    from .delivery import Mailbox
    from .expenses import Expense
    from .lifecycle import issue_document

    user, oid = new_business("Joju Sample", "Alpine Studio · Sandbox", "owner@example.test", None,
                             password_hash="", branding={"swiss_qr": False})
    g._login_user = user
    g.integration_membership = db.session.get(Membership, (user.id, oid))
    key = ApiKey(name="Sandbox", created_by=user.id, organization_id=oid, can_issue=True, can_manage=True,
                 prefix="sample", token_hash=_hash(secrets.token_hex(24)))
    today = business_today()
    db.session.add_all([key, Expense(organization_id=oid, label="Sample office rent", amount=Decimal("750"),
                                     start_date=today, currency="CHF", anchor_day=today.day),
                        Mailbox(organization_id=oid, address="billing@example.test", host="invalid.invalid",
                                port=587, credential="disabled")])
    db.session.flush()
    g.integration_key_id = key.id
    from .models import Customer, Product, TaxRate
    from .payment_service import register_payment
    from .validation import CUSTOMER
    buyer = {"name": "Alpine AG", "email": "buyer@example.test", "country": "CH"}
    db.session.add_all([
        TaxRate(organization_id=oid, name="MWST", rate=Decimal("8.1"), is_default=True),
        Customer(organization_id=oid, external_id="crm-104", **{**CUSTOMER, **buyer, "city": "Zürich"}),
        Customer(organization_id=oid, external_id="crm-105", **{**CUSTOMER, "name": "Atelier Léman",
            "city": "Lausanne", "email": "studio@example.test"}),
        Product(organization_id=oid, external_id="shop-1", name="Design", sku="DESIGN", price=Decimal("120"),
                description="Design consultation", unit="h"),
        Product(organization_id=oid, external_id="shop-2", name="Print", sku="PRINT", price=Decimal("18.50"),
                description="Proof print", unit="pcs", tax=Decimal("0")),
    ])
    db.session.flush()
    for kind in ("invoice", "quote"):
        doc = create_draft(kind)
        payload = {"customer": buyer, "currency": "CHF",
                   "items": [{"name": "Design", "price": "120.00", "quantity": "2.5"}]}
        data = _document(doc, payload, kind=kind)
        data["customer"]["id"] = 1
        data["items"] = [{"product_id": 1, "quantity": "2.5"}]
        apply_document(doc, data)
        issue_document(doc)
        if kind == "invoice":
            register_payment(doc, {"amount": "84.30", "method": "Transfer", "reference": "Sample deposit"})
            db.session.add(ApiInvoice(organization_id=oid, key_id=key.id, invoice_id=doc.id,
                                      idempotency_hash=_hash("seed:" + secrets.token_hex()), body_hash=_hash("seed")))


def _sample_links(value):
    """Only rewrite Joju-generated links. Preserve notes and other caller data verbatim."""
    if isinstance(value, list):
        for row in value:
            _sample_links(row)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"pdf_url", "reminders_url"} and isinstance(item, str):
                if item.startswith("/api/v1/"):
                    value[key] = item.replace("/api/v1/", "/api/sandbox/v1/", 1)
                elif item.startswith("/api/invoices/"):
                    value[key] = item.replace("/api/invoices/", "/api/sandbox/workspace/v1/invoices/", 1)
            elif isinstance(item, (dict, list)):
                _sample_links(item)


def _run(state, path=None):
    """Bind only local data. Never forward the HTTP request, cookies or token."""
    parent = current_app._get_current_object()
    child = Flask("app")
    child.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_ENGINE_OPTIONS={"poolclass": StaticPool},
                        SECRET_KEY=secrets.token_hex(32), SANDBOX=True, PRODUCTION=False, DEMO_MODE=False,
                        PUBLIC_URL="https://sandbox.invalid", MAX_CONTENT_LENGTH=64 * 1024)
    # Resolve the usual route and url_for() links, without dispatching middleware
    # or loading the caller's live Flask-Login session.
    child.url_map = parent.url_map
    db.init_app(child)
    with child.test_request_context(path or "/", method=request.method if path else "GET",
            data=request.get_data() if path else None, query_string=request.args if path else None,
            content_type=request.content_type, headers={k: request.headers[k] for k in ("Idempotency-Key",) if k in request.headers}):
        g.sandbox = True
        try:
            if not path:
                g.seeding = True
                db.create_all()
                db.session.connection().exec_driver_sql(
                    "CREATE TABLE simulation(id INTEGER PRIMARY KEY, stream TEXT, payload TEXT)")
                _seed()
                result = None
            else:
                db.session.connection().connection.driver_connection.deserialize(state[0])
                if path == "/api/connection":
                    from datetime import datetime, timezone
                    from .api_permissions import catalog
                    with parent.app_context():
                        allowed = []
                        for entry in catalog().values():
                            if entry["scope"] == "custom":
                                pattern = "/api/workspace/v1" + entry["path"]
                                route = re.sub(r"\{[^}]+\}", "1", pattern)
                                rule, _ = parent.url_map.bind("sandbox.invalid").match(route, method=entry["method"])
                                if parent.extensions["workspace_api"].get(rule) in WORKSPACE:
                                    allowed.append(entry["id"])
                            elif entry["path"].startswith(("/api/v1/invoices", "/api/v1/expenses")):
                                allowed.append(entry["id"])
                    return jsonify(company={"id": 1, "name": "Alpine Studio · Sandbox"}, scope="sandbox",
                        environment="sandbox", authentication="test_token", expires_at=datetime.fromtimestamp(state[1], timezone.utc).isoformat(),
                        permissions=sorted(allowed))
                if path in ("/api/events", "/api/inbox"):
                    rows = db.session.connection().exec_driver_sql(
                        "SELECT payload FROM simulation WHERE stream=? ORDER BY id DESC LIMIT 100",
                        (path.split("/")[-1],))
                    return jsonify(items=[json.loads(row[0]) for row in rows])
                g._login_user = db.session.get(User, 1)
                g.integration_membership = db.session.get(Membership, (1, 1))
                key = db.session.get(ApiKey, 1)
                g.integration_key_id = key.id
                public = request.blueprint == "integrations" and request.endpoint.split(".")[-1] in PUBLIC
                if public:
                    origin = request.endpoint
                    g.integration_scope = "expenses" if origin.endswith("expense") or origin.endswith("expenses") else "invoices"
                else:
                    origin = parent.extensions["workspace_api"].get(request.endpoint)
                    if origin not in WORKSPACE:
                        abort(404, "This operation is not available in the sandbox.")
                    g.integration_scope = "workspace"
                    g.workspace_api_key = key
                if origin in {"workspace_delivery.send_invoice", "api.deliver"} and request.method == "POST":
                    if not request.headers.get("Idempotency-Key"):
                        abort(422, "Provide an Idempotency-Key.")
                # The sandbox token grants the static allowlist above. Reuse the actual
                # business logic with the synthetic owner and no live credentials.
                handler = inspect.unwrap(parent.view_functions[origin])
                args = (key,) if public else ()
                result = child.make_response(handler(*args, **request.view_args))
                if "Location" in result.headers:
                    result.headers["Location"] = result.headers["Location"].replace("/api/v1/", "/api/sandbox/v1/")
                if result.is_json:
                    payload = result.get_json()
                    _sample_links(payload)
                    result.set_data(child.json.dumps(payload))
                from .api_protocol import stamp
                stamp(result)
                result.headers["X-Joju-Sandbox"] = "1"
            db.session.commit()
            state[0] = db.session.connection().connection.driver_connection.serialize()
            return result
        finally:
            db.session.remove()
            db.engine.dispose()


@bp.before_request
def protect():
    g.sandbox = True
    request.max_content_length = 65536
    if request.endpoint == "api_sandbox.start":
        if "Authorization" in request.headers or not request.is_json or request.get_json() != {}:
            abort(400, "Send an empty JSON object without credentials.")
        return
    match = re.fullmatch(r"(?i:Bearer) (joju_test_[A-Za-z0-9_-]{43})", request.headers.get("Authorization", ""))
    if not match:
        abort(401, "Use a temporary sandbox token.")
    g.sandbox_token = match[1]


@bp.post("/sessions")
@limiter.limit("8 per hour")
@limiter.limit("240 per hour", key_func=lambda: "sandbox-starts")
def start():
    token = "joju_test_" + secrets.token_urlsafe(32)
    with current_app.extensions["sandbox_sessions"].edit(token, create=True) as state:
        _run(state)
    return jsonify(token=token, expires_in=TTL, api_base="/api/sandbox/v1",
                   workspace_base="/api/sandbox/workspace/v1", invoice_id=1, quote_id=2), 201


@bp.delete("/sessions")
@limiter.limit("30 per minute")
def discard():
    with current_app.extensions["sandbox_sessions"].edit(g.sandbox_token, delete=True):
        pass
    return "", 204


@bp.get("/connection", defaults={"stream": "connection"})
@bp.get("/inbox", defaults={"stream": "inbox"})
@bp.get("/events", defaults={"stream": "events"})
@limiter.limit("40 per minute")
def simulation(stream):
    with current_app.extensions["sandbox_sessions"].edit(g.sandbox_token) as state:
        return _run(state, "/api/" + stream)


@bp.route("/<path:route>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@limiter.limit("40 per minute")
def operation(route):
    if not re.fullmatch(r"(?:workspace/)?v1/[a-zA-Z0-9_./-]+", route) or ".." in route:
        abort(404)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not request.is_json:
        abort(415)
    with current_app.extensions["sandbox_sessions"].edit(g.sandbox_token) as state:
        return _run(state, "/api/" + route)


def register(app):
    app.extensions["sandbox_sessions"] = Sessions(app)
    app.register_blueprint(bp)
