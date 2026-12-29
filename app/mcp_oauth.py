"""One predefined public OAuth client. No dynamic registration or refresh tokens."""
from datetime import timedelta
from hashlib import sha256
import hmac
import json
import re
import secrets
import time
from urllib.parse import urlencode

from authlib.oauth2.rfc7636 import create_s256_code_challenge
from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session
from flask_login import current_user
from sqlalchemy import update

from .access import audit, org_id, require_write, scoped
from .extensions import csrf, db, limiter
from .integrations import ASSISTANT_PERMISSIONS, ApiKey, active_key
from .models import Organization, TenantRecord, utc_timestamp, utcnow
from .public_urls import is_public_origin_request, public_origin

bp = Blueprint("mcp_oauth", __name__)
CLIENT = "joju-chatgpt"
SCOPE = "joju:assistant"
LIFETIME = 3600
_CALLBACK = re.compile(r"https://chatgpt\.com/(?:connector_platform_oauth_redirect|connector/oauth/[a-zA-Z0-9_-]{1,180})")
_SECRET = r"[a-zA-Z0-9_-]{43}"


class McpGrant(TenantRecord, db.Model):
    __tablename__ = "mcp_grants"
    key_id = db.Column(db.ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=False)
    binding = db.Column(db.String(64), nullable=False)
    challenge = db.Column(db.String(43), nullable=False)
    code_hash = db.Column(db.String(64), nullable=False, unique=True)
    token_hash = db.Column(db.String(64), unique=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)


def purge_expired():
    return McpGrant.query.filter(McpGrant.expires_at <= utcnow()).delete(synchronize_session=False)


def revoke_workspace(organization_id):
    return McpGrant.query.filter_by(organization_id=organization_id).delete(synchronize_session=False)


def allowed_callback():
    uri = current_app.config.get("MCP_REDIRECT_URI") or ""
    if not isinstance(uri, str) or not _CALLBACK.fullmatch(uri):
        return None
    if (current_app.config["PRODUCTION"] or not current_app.testing) and not is_public_origin_request():
        return None
    return uri


def _digest(value):
    return sha256(value.encode()).hexdigest()


def _binding(key):
    # A different registered redirect, service, permission set, key rotation
    # or owner invalidates both pending codes and active access tokens.
    issuer = public_origin()
    return _digest(json.dumps([issuer, issuer + "/mcp", CLIENT, SCOPE, allowed_callback(), key.organization_id,
                               key.created_by, key.id, key.token_hash, key.permissions,
                               key.limit_currency, str(key.max_amount)]))


def challenge():
    if not allowed_callback():
        return "Bearer"
    return f'Bearer resource_metadata="{public_origin()}/.well-known/oauth-protected-resource/mcp", scope="{SCOPE}"'


@bp.before_request
def configured():
    if not allowed_callback():
        abort(404)


@bp.get("/.well-known/oauth-protected-resource")
@bp.get("/.well-known/oauth-protected-resource/mcp")
def resource_metadata():
    issuer = public_origin()
    return jsonify(resource=issuer + "/mcp", authorization_servers=[issuer], scopes_supported=[SCOPE],
                   bearer_methods_supported=["header"], resource_documentation=issuer + "/api-docs")


@bp.get("/.well-known/oauth-authorization-server")
def issuer_metadata():
    issuer = public_origin()
    return jsonify(issuer=issuer, authorization_endpoint=issuer + "/oauth/authorize",
                   token_endpoint=issuer + "/oauth/token", scopes_supported=[SCOPE],
                   response_types_supported=["code"], response_modes_supported=["query"],
                   authorization_response_iss_parameter_supported=True, grant_types_supported=["authorization_code"],
                   token_endpoint_auth_methods_supported=["none"], code_challenge_methods_supported=["S256"])


def _single(values, allowed):
    return all(key in allowed and len(values.getlist(key)) == 1 for key in values)


def _allowed(key):
    return bool(key and key.scope == "assistant" and not key.can_reconcile
                and isinstance(key.permissions, list) and key.permissions
                and all(p in ASSISTANT_PERMISSIONS for p in key.permissions) and active_key(key))


def _proof(key, nonce):
    # Bind the displayed permissions to this particular consent page.
    return hmac.digest(nonce.encode(), _binding(key).encode(), "sha256").hex()


@bp.get("/oauth/authorize")
@limiter.limit("30 per minute")
def authorize():
    fields = request.args
    if (not _single(fields, {"client_id", "redirect_uri", "resource", "response_type", "state", "scope",
                             "code_challenge", "code_challenge_method", "response_mode"})
            or fields.get("client_id") != CLIENT or fields.get("redirect_uri") != allowed_callback()
            or fields.get("resource") != public_origin() + "/mcp" or fields.get("scope", SCOPE) != SCOPE
            or fields.get("response_type") != "code" or fields.get("response_mode", "query") != "query"
            or fields.get("code_challenge_method") != "S256"
            or not re.fullmatch(_SECRET, fields.get("code_challenge", ""))
            or not re.fullmatch(r"[\x21-\x7e]{1,1024}", fields.get("state", ""))):
        # Never redirect to supplied data on invalid or ambiguous requests.
        return jsonify(error="invalid_request"), 400
    if not current_user.is_authenticated:
        return render_template("mcp_consent.html", signed_in=False)
    if g.get("public_demo") or session.get("demo_token"):
        abort(403)
    require_write(owner=True)
    nonce = secrets.token_urlsafe(24)
    session["mcp_consent"] = {"at": int(time.time()), "owner": current_user.id, "workspace": org_id(),
                              "nonce": nonce, "redirect": allowed_callback(), "challenge": fields["code_challenge"],
                              "state": fields["state"]}
    keys = scoped(ApiKey).filter_by(created_by=current_user.id, scope="assistant", revoked_at=None)
    options = [(key, _proof(key, nonce)) for key in keys.order_by(ApiKey.id.desc()) if _allowed(key)]
    return render_template("mcp_consent.html", signed_in=True, options=options, nonce=nonce, oid=org_id())


def _callback_response(state, **result):
    return redirect(allowed_callback() + "?" + urlencode({"state": state, "iss": public_origin(), **result}), code=303)


@bp.post("/oauth/authorize")
@limiter.limit("15 per minute")
def consent():
    if not current_user.is_authenticated or g.get("public_demo") or session.get("demo_token"):
        abort(403)
    require_write(owner=True)
    flow = session.pop("mcp_consent", None)
    if (not flow or not 0 <= time.time() - flow["at"] <= 600 or flow["owner"] != current_user.id
            or flow["workspace"] != org_id() or flow["redirect"] != allowed_callback()
            or not _single(request.args, {"workspace"}) or request.args.get("workspace") != str(org_id())
            or not _single(request.form, {"csrf_token", "nonce", "decision", "key", "proof"})
            or request.form.get("nonce") != flow["nonce"]):
        abort(400)
    if request.form.get("decision") == "deny":
        return _callback_response(flow["state"], error="access_denied")
    key_id = request.form.get("key", "")
    if request.form.get("decision") != "allow" or not re.fullmatch(r"[0-9]{1,10}", key_id):
        abort(400)
    # Pausing locks this row before invalidating all of the company's grants.
    db.session.scalar(db.select(Organization.id).where(Organization.id == org_id()).with_for_update(read=True))
    key = scoped(ApiKey).filter_by(id=int(key_id), created_by=current_user.id).with_for_update().first()
    if not _allowed(key) or not hmac.compare_digest(
            _proof(key, flow["nonce"]).encode(), request.form.get("proof", "").encode()):
        abort(403)
    code = "jc_" + secrets.token_urlsafe(32)
    db.session.add(McpGrant(organization_id=org_id(), key_id=key.id, binding=_binding(key),
                            challenge=flow["challenge"], code_hash=_digest(code),
                            expires_at=utcnow() + timedelta(seconds=120)))
    audit("mcp_authorized", details={"api_key_id": key.id})
    db.session.commit()
    return _callback_response(flow["state"], code=code)


def _locked_key(grant):
    query = ApiKey.query.filter_by(id=grant.key_id, organization_id=grant.organization_id)
    if db.engine.dialect.name == "sqlite":
        query.update({"id": ApiKey.id}, synchronize_session=False)
    key = query.populate_existing().with_for_update().first()
    if _allowed(key) and hmac.compare_digest(grant.binding, _binding(key)):
        return key
    return None


@bp.post("/oauth/token")
@csrf.exempt
@limiter.limit("30 per minute")
def token():
    fields = request.form
    if (request.mimetype != "application/x-www-form-urlencoded" or request.args or request.headers.get("Authorization")
            or not _single(fields, {"grant_type", "client_id", "redirect_uri", "resource", "code", "code_verifier"})
            or fields.get("client_id") != CLIENT or fields.get("redirect_uri") != allowed_callback()
            or fields.get("resource") != public_origin() + "/mcp" or fields.get("grant_type") != "authorization_code"):
        return jsonify(error="invalid_request"), 400
    code, verifier = fields.get("code", ""), fields.get("code_verifier", "")
    if not re.fullmatch("jc_" + _SECRET, code) or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
        return jsonify(error="invalid_grant"), 400
    now, access = utcnow(), "ja_" + secrets.token_urlsafe(32)
    hash_value, proof = _digest(code), create_s256_code_challenge(verifier)
    # Atomic compare and exchange even on SQLite. A repeated valid exchange
    # also invalidates the original token, so only one client can use a code.
    grant = db.session.scalar(
        update(McpGrant).where(McpGrant.code_hash == hash_value, McpGrant.challenge == proof,
                               McpGrant.token_hash.is_(None), McpGrant.expires_at > now)
        .values(token_hash=_digest(access), expires_at=now + timedelta(seconds=LIFETIME))
        .returning(McpGrant)
    )
    if not grant:
        McpGrant.query.filter_by(code_hash=hash_value, challenge=proof).delete(synchronize_session=False)
        db.session.commit()
        return jsonify(error="invalid_grant"), 400
    key = _locked_key(grant)
    if not key:
        db.session.delete(grant)
        db.session.commit()
        return jsonify(error="invalid_grant"), 400
    lifetime = LIFETIME
    if key.expires_at:
        lifetime = min(lifetime, int((utc_timestamp(key.expires_at) - now).total_seconds()))
        if lifetime <= 0:
            db.session.rollback()
            return jsonify(error="invalid_grant"), 400
        grant.expires_at = now + timedelta(seconds=lifetime)
    db.session.commit()
    return jsonify(access_token=access, token_type="Bearer", scope=SCOPE, expires_in=lifetime), 200, {"Pragma": "no-cache"}


def oauth_key():
    """Resolve OAuth only on the MCP transport. Caller records activity and commits."""
    if not allowed_callback() or request.path != "/mcp" or request.method != "POST":
        return None
    match = re.fullmatch(r"(?i:Bearer) (ja_" + _SECRET + ")", request.headers.get("Authorization", ""))
    if not match:
        return None
    grant = McpGrant.query.filter_by(token_hash=_digest(match[1])).filter(
        McpGrant.expires_at > utcnow()).with_for_update().first()
    if not grant:
        return None
    key = _locked_key(grant)
    if key:
        key.last_used_at = utcnow()
    return key
