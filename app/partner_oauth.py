"""Confidential SaaS clients. Authorization code with PKCE, explicit operation consent.

Each authorization has a dedicated, revocable custom connection. No API key
secret is created or given to the client. MCP has its own independent issuer.
"""
import base64
import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session
from flask_login import current_user, login_required
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import update

from .access import audit, org_id, require_write, scoped
from .api_permissions import catalog
from .auth import reserved_address
from .automations import automations_paused
from .extensions import csrf, db, limiter
from .integrations import ApiKey, _hash, _metadata, _scope, active_key, authenticate_key
from .models import Organization, TenantRecord, utc_timestamp, utcnow
from .public_urls import is_public_origin_request, public_origin
from .services import as_utc
from .validation import integer, text

bp = Blueprint("partner", __name__)
PUBLIC = re.compile(r"https://(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}/[A-Za-z0-9._~/-]*")
MAX_SCOPE = 30


class Client(TenantRecord, db.Model):
    __tablename__ = "partner_clients"
    name = db.Column(db.String(64), nullable=False)
    identifier = db.Column(db.String(40), nullable=False, unique=True)
    redirect_uri = db.Column(db.String(500), nullable=False)
    secret_hash = db.Column(db.String(64), nullable=False)
    revoked_at = db.Column(db.DateTime(timezone=True))


class Grant(TenantRecord, db.Model):
    __tablename__ = "partner_grants"
    key_id = db.Column(db.ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=False, unique=True)
    # Different tenants. A closing developer account disables its grants without
    # deleting client companies' audit records, invoices or retry pointers.
    client = db.Column(db.String(40), nullable=False, index=True)
    challenge = db.Column(db.String(43), nullable=False)
    code_hash = db.Column(db.String(64), nullable=False, unique=True)
    token_hash = db.Column(db.String(64), unique=True)
    refresh_hash = db.Column(db.String(64), unique=True)
    access_expires = db.Column(db.DateTime(timezone=True))


def _available():
    if (current_app.config["PRODUCTION"] or not current_app.testing) and not is_public_origin_request():
        abort(404)


def _owner():
    require_write(owner=True)
    if (not current_user.email_verified_at or g.get("public_demo") or session.get("demo_token")
            or (reserved_address(current_user.email) and not current_app.testing)):
        abort(403)


def _allowed():
    return {entry["id"]: entry for entry in catalog().values() if entry["scope"] == "custom"}


@bp.get("/.well-known/oauth-authorization-server/api")
def metadata():
    _available()
    issuer = public_origin() + "/api"
    base = issuer + "/oauth"
    return jsonify(issuer=issuer, authorization_endpoint=base + "/authorize", token_endpoint=base + "/token",
                   revocation_endpoint=base + "/revoke", response_types_supported=["code"],
                   scopes_supported=sorted(_allowed()), code_challenge_methods_supported=["S256"],
                   grant_types_supported=["authorization_code", "refresh_token"],
                   token_endpoint_auth_methods_supported=["client_secret_basic"],
                   revocation_endpoint_auth_methods_supported=["client_secret_basic"],
                   authorization_response_iss_parameter_supported=True)


@bp.route("/settings/developers", methods=["POST","GET"])
@login_required
@limiter.limit("10 per minute", methods=["POST"])
def settings():
    _available()
    _owner()
    secret = client_id = None
    if request.method == "POST":
        if request.args.get("workspace") != str(org_id()):
            abort(409)
        if "revoke" in request.form:
            app = scoped(Client).filter_by(id=integer(request.form["revoke"], "client", 1)).first_or_404()
            app.revoked_at = utcnow()
            audit("client_revoked", details={"app": app.id})
            db.session.commit()
            return redirect("/settings/developers", code=303)
        uri = text(request.form.get("redirect_uri"), "redirect_uri", maximum=500)
        if not PUBLIC.fullmatch(uri) or any(s in {".", ".."} for s in urlsplit(uri).path.split("/")):
            abort(422, "Use an exact HTTPS callback with a path, without query or fragment.")
        if scoped(Client).filter_by(revoked_at=None).count() >= 20:
            abort(409, "Revoke an unused app first.")
        secret = secrets.token_urlsafe(32)
        client_id = "jo_" + secrets.token_urlsafe(20)
        app = Client(name=text(request.form.get("name"), "name", required=True, maximum=64),
                     organization_id=org_id(), identifier=client_id,
                     redirect_uri=uri, secret_hash=_hash(secret))
        db.session.add(app)
        db.session.flush()
        audit("client_registered", details={"app": app.id})
        db.session.commit()
    return render_template("partner.html", clients=scoped(Client).filter_by(revoked_at=None).order_by(
        Client.id.desc()).all(), secret=secret, client_id=client_id, oid=org_id())


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="joju-saas-consent-v1")


@bp.get("/api/oauth/authorize")
@limiter.limit("30 per minute")
def authorize():
    _available()
    args = request.args
    fields = {"client_id","redirect_uri","response_type","code_challenge","code_challenge_method","state","scope"}
    if set(args) != fields or any(len(args.getlist(k)) != 1 for k in fields):
        abort(400)
    app = Client.query.filter_by(identifier=args["client_id"], revoked_at=None).first()
    if (not app or app.redirect_uri != args["redirect_uri"] or args["response_type"] != "code"
            or args["code_challenge_method"] != "S256"
            or not re.fullmatch(r"[\w-]{43}", args["code_challenge"], re.ASCII)
            or not re.fullmatch(r"[a-zA-Z0-9._~-]{8,256}", args["state"])):
        abort(400)
    operations = _allowed()
    selected = args["scope"].split(" ")
    if (not 1 <= len(selected) <= MAX_SCOPE or len(set(selected)) != len(selected)
            or not all(s in operations for s in selected)):
        abort(400, "Invalid operation scope.")
    if not current_user.is_authenticated:
        return render_template("partner_consent.html", oauth_app=app)
    _owner()
    session["oauth_nonce"] = secrets.token_urlsafe(24)
    proof = _serializer().dumps(dict(nonce=session["oauth_nonce"], owner=current_user.id,
        oid=org_id(), client=app.identifier, state=args["state"], challenge=args["code_challenge"],
        grants=selected))
    g.oauth_callback = app.redirect_uri
    return render_template("partner_consent.html", oauth_app=app, proof=proof, oid=org_id(),
        company=db.session.get(Organization,org_id()).name, operations=[operations[s] for s in selected])


@bp.post("/api/oauth/authorize")
@limiter.limit("15 per minute")
def consent():
    _available()
    if not current_user.is_authenticated:
        abort(403)
    _owner()
    try:
        grant = _serializer().loads(request.form.get("proof",""), max_age=600)
    except BadData:
        abort(400)
    if (session.pop("oauth_nonce",None) != grant["nonce"] or grant["owner"] != current_user.id
            or grant["oid"] != org_id() or request.args.get("workspace") != str(org_id())):
        abort(409)
    client = Client.query.filter_by(identifier=grant["client"], revoked_at=None).first_or_404()
    g.oauth_callback = client.redirect_uri
    values = {"state":grant["state"], "iss":public_origin() + "/api"}
    if request.form.get("decision") != "allow":
        values["error"] = "access_denied"
    else:
        if automations_paused(org_id()) or set(grant["grants"]) - _allowed().keys():
            abort(403)
        code = secrets.token_urlsafe(32)
        key = ApiKey(organization_id=org_id(), created_by=current_user.id, scope="custom",
                     name="OAuth · "+client.name, prefix="oauth_"+secrets.token_hex(5),
                     token_hash=_hash(secrets.token_hex(32)), permissions=grant["grants"],
                     expires_at=utcnow()+timedelta(days=90))
        db.session.add(key)
        db.session.flush()
        db.session.add(Grant(organization_id=org_id(), client=client.identifier, key_id=key.id,
                             challenge=grant["challenge"], code_hash=_hash(code)))
        audit("oauth_authorized", details={"client":client.identifier, "api_key_id":key.id})
        db.session.commit()
        values["code"] = code
    return redirect(client.redirect_uri+"?"+urlencode(values), code=303)


def _challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def _refresh(grant):
    # Authenticated family ID lets us recognize any stale refresh token,
    # without storing an ever-growing list of bearer credentials.
    raw = str(grant.id) + "." + secrets.token_urlsafe(32)
    signature = hmac.digest(current_app.secret_key.encode(), ("oauth-refresh:"+raw).encode(), "sha256")
    return raw + "." + signature.hex()


def _revoke(grant):
    key = db.session.get(ApiKey, grant.key_id)
    key.revoked_at = utcnow()
    grant.refresh_hash = grant.token_hash = None
    db.session.commit()


@bp.post("/api/oauth/token")
@bp.post("/api/oauth/revoke")
@csrf.exempt
@limiter.limit("40 per minute")
def exchange():
    _available()
    auth = request.authorization
    if not auth or auth.type != "basic" or not auth.username or not auth.password:
        return jsonify(error="invalid_client"), 401, {"WWW-Authenticate":"Basic"}
    app = Client.query.filter_by(identifier=auth.username, revoked_at=None).first()
    if not app or not hmac.compare_digest(app.secret_hash, _hash(auth.password)):
        return jsonify(error="invalid_client"), 401, {"WWW-Authenticate":"Basic"}
    form = request.form
    if request.mimetype != "application/x-www-form-urlencoded" or any(len(form.getlist(k)) != 1 for k in form):
        return jsonify(error="invalid_request"), 400
    query = Grant.query.filter_by(client=app.identifier)
    if db.engine.dialect.name == "sqlite":
        db.session.execute(update(Client).filter_by(id=app.id).values(name=Client.name))
    if request.path.endswith("/revoke"):
        if not form.get("token"):
            return jsonify(error="invalid_request"),400
        digest = _hash(form["token"])
        grant = query.filter(db.or_(Grant.token_hash == digest, Grant.refresh_hash == digest)).with_for_update().first()
        if grant:
            _revoke(grant)
        return "", 200
    invalid = (jsonify(error="invalid_grant"),400)
    now = utcnow()
    if form.get("grant_type") == "authorization_code":
        verifier = form.get("code_verifier","")
        grant = query.filter_by(code_hash=_hash(form.get("code",""))).with_for_update().first()
        if (not grant or form.get("redirect_uri") != app.redirect_uri
                or not re.fullmatch(r"[a-zA-Z0-9._~-]{43,128}",verifier)
                or not hmac.compare_digest(_challenge(verifier), grant.challenge)):
            return invalid
        if grant.token_hash:
            _revoke(grant)
            return invalid
        if utc_timestamp(grant.created_at) + timedelta(minutes=2) <= now:
            return invalid
    elif form.get("grant_type") == "refresh_token":
        token = form.get("refresh_token","")
        if not re.fullmatch(r"[1-9][0-9]{0,9}\.[A-Za-z0-9_-]{43}\.[0-9a-f]{64}",token):
            return invalid
        raw, signature = token.rsplit(".",1)
        if not hmac.compare_digest(signature, hmac.digest(current_app.secret_key.encode(),
                ("oauth-refresh:"+raw).encode(),"sha256").hex()):
            return invalid
        grant = query.filter_by(id=int(raw.split(".")[0])).with_for_update().first()
        if not grant or not grant.refresh_hash:
            return invalid
        if not hmac.compare_digest(grant.refresh_hash,_hash(token)):
            _revoke(grant)
            return invalid
    else:
        return jsonify(error="unsupported_grant_type"), 400
    key = ApiKey.query.filter_by(id=grant.key_id, organization_id=grant.organization_id).with_for_update().first()
    if not active_key(key):
        return invalid
    token = "joat_" + secrets.token_urlsafe(32)
    refresh = _refresh(grant)
    grant.token_hash = _hash(token)
    grant.refresh_hash = _hash(refresh)
    grant.access_expires = min(utc_timestamp(key.expires_at), now+timedelta(hours=1))
    seconds = int((grant.access_expires-now).total_seconds())
    db.session.commit()
    return jsonify(access_token=token, refresh_token=refresh, expires_in=seconds,
                   token_type="Bearer", scope=" ".join(key.permissions))


def bearer(value, *, read_only=False):
    _available()
    query = Grant.query.join(Client, Client.identifier == Grant.client).filter(
        Client.revoked_at.is_(None), Grant.token_hash == _hash(value), Grant.access_expires > utcnow())
    if not read_only:
        query = query.with_for_update(of=Grant)
    grant = query.first()
    if not grant:
        return None
    key = ApiKey.query.filter_by(id=grant.key_id, organization_id=grant.organization_id)
    if not read_only:
        key = key.with_for_update()
    key = key.first()
    if not key or key.scope != "custom" or not key.prefix.startswith("oauth_"):
        return None
    if not read_only:
        key.last_used_at = utcnow()
    g.oauth_expiration = grant.access_expires
    return key


@bp.get("/api/connection")
@limiter.limit("60 per minute")
def connection():
    key = authenticate_key(scope=None)
    permissions = key.permissions
    scope = _scope(key)
    if permissions is None:
        permissions = [e["id"] for e in catalog().values()
                       if e["scope"] == ("custom" if scope=="workspace" else scope)]
    expiration = g.get("oauth_expiration") or key.expires_at
    return jsonify(company={"id":key.organization_id, "name":db.session.get(Organization,key.organization_id).name},
                   scope=scope, permissions=permissions, environment="production" if current_app.config["PRODUCTION"]
                   else "development", expires_at=as_utc(expiration) if expiration else None,
                   authentication="oauth2" if g.get("oauth_expiration") else "api_key",
                   **{k:v for k,v in _metadata(key).items() if k in (
                       "can_issue","can_manage","can_reconcile","max_amount","limit_currency")})
