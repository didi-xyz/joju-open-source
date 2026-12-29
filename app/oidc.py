"""Google and Microsoft sign-in. Store the provider identity, never its tokens."""

import hmac
import re
import secrets
import time

import requests
from authlib.integrations.base_client import OAuthError
from authlib.integrations.requests_client import OAuth2Session
from authlib.oidc.core import CodeIDToken
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from . import auth
from .extensions import limiter
from .i18n import request_language, translate
from .models import Membership, OIDCIdentity
from .suspension import current_flow, locked_account
from .validation import business_country, email, text

bp = Blueprint("oidc", __name__, url_prefix="/auth")
_TTL = 600
_GOOGLE_ISSUER = "https://accounts.google.com"
_MS_ISSUER = "https://login.microsoftonline.com/{tenantid}/v2.0"
_MS_COMMON = "https://login.microsoftonline.com/common"
_PROVIDERS = {
    "google": {
        "name": "Google",
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "keys": "https://www.googleapis.com/oauth2/v3/certs",
    },
    "microsoft": {
        "name": "Microsoft",
        "authorize": _MS_COMMON + "/oauth2/v2.0/authorize",
        "token": _MS_COMMON + "/oauth2/v2.0/token",
        "keys": _MS_COMMON + "/discovery/v2.0/keys",
    },
}


def enabled_providers():
    """Never derive the callback URL from a request's Host header."""
    config = current_app.config
    origin = config.get("PUBLIC_URL") or ""
    if not (origin.startswith("https://") or (
            not config["PRODUCTION"] and re.fullmatch(r"http://(?:localhost|127\.0\.0\.1)(?::\d+)?", origin))):
        return {}
    return {
        key: spec["name"] for key, spec in _PROVIDERS.items()
        if all((config.get(key.upper() + suffix) or "").strip() for suffix in ("_CLIENT_ID", "_CLIENT_SECRET"))
    }


def _client(provider):
    config = current_app.config
    return OAuth2Session(
        config[provider.upper() + "_CLIENT_ID"], config[provider.upper() + "_CLIENT_SECRET"],
        redirect_uri=config["PUBLIC_URL"] + url_for("oidc.callback", provider=provider),
        token_endpoint_auth_method="client_secret_post", scope="openid email profile",
        code_challenge_method="S256", default_timeout=10,
    )


@bp.get("/<provider>")
@limiter.limit("20 per minute")
def start(provider):
    if current_user.is_authenticated:
        return redirect("/")
    if provider not in enabled_providers():
        abort(404)
    language = request_language()
    origin = current_app.config["PUBLIC_URL"]
    if current_app.config["PRODUCTION"] and request.host_url.rstrip("/") != origin:
        return redirect(origin + url_for("oidc.start", provider=provider, lang=language))
    session.pop("oidc_registration", None)
    flow = {
        "provider": provider, "language": language, "issued": time.time(),
        "state": secrets.token_urlsafe(32), "nonce": secrets.token_urlsafe(32),
        "verifier": secrets.token_urlsafe(48),
    }
    with _client(provider) as client:
        location, _ = client.create_authorization_url(
            _PROVIDERS[provider]["authorize"], state=flow["state"], nonce=flow["nonce"],
            code_verifier=flow["verifier"], prompt="select_account",
        )
    session["oidc_flow"] = flow
    return redirect(location)


def _issuer(provider, claims, key):
    if provider == "google":
        if claims["iss"] not in (_GOOGLE_ISSUER, "accounts.google.com"):
            raise ValueError("Unexpected issuer")
        return _GOOGLE_ISSUER
    # Microsoft common serves both tenant-specific and templated signing keys.
    # Bind the signature, tenant and issuer together, including personal accounts.
    tenant = claims["tid"]
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", tenant):
        raise ValueError("Invalid tenant")
    issuer = _MS_ISSUER.format(tenantid=tenant)
    if claims["iss"] != issuer or key.get("issuer") not in (_MS_ISSUER, issuer):
        raise ValueError("Unexpected tenant or key issuer")
    return issuer


def _authenticate(provider, code, flow):
    spec = _PROVIDERS[provider]
    # Neither callback parameters nor token headers can specify a remote URL.
    with _client(provider) as client:
        token = client.fetch_token(
            spec["token"], grant_type="authorization_code", code=code,
            code_verifier=flow["verifier"], allow_redirects=False,
        )
        client_id = client.client_id
    response = requests.get(spec["keys"], timeout=8, allow_redirects=False)
    response.raise_for_status()
    jwks = response.json()
    signed = jwt.decode(token["id_token"], KeySet.import_key_set(jwks), algorithms=["RS256"])
    key, = [entry for entry in jwks["keys"] if entry.get("kid") == signed.header["kid"]]
    issuer = _issuer(provider, signed.claims, key)
    claims = CodeIDToken(
        signed.claims, signed.header, options={"aud": {"value": client_id}},
        params={"nonce": flow["nonce"], "client_id": client_id, "access_token": token["access_token"]},
    )
    claims.validate(leeway=45)
    if not re.fullmatch(r"[!-~]{1,255}", claims["sub"]):
        raise ValueError("Invalid subject")
    identity = {"provider": provider, "issuer": issuer, "subject": claims["sub"]}
    return identity, claims


def _failure(language):
    flash(translate(
        language, "Sign-in failed. Please try again or sign in with email.",
        "Anmeldung fehlgeschlagen. Versuche es erneut oder melde dich per E-Mail an.",
        "Échec de la connexion. Réessayez ou connectez-vous par e-mail.",
        "Accesso non riuscito. Riprova o accedi tramite e-mail.",
    ), "error")
    return redirect(url_for("auth.login", lang=language))


def _returning_user(link, language, issued):
    user = locked_account(id=link.user_id)
    if not current_flow(user, issued) or not user.email_verified_at or auth.reserved_address(user.email):
        return _failure(language)
    member = Membership.query.filter_by(user_id=user.id).order_by(
        (Membership.role == "owner").desc(), Membership.organization_id,
    ).first()
    if not member:
        auth._sign_in(user, None, "signed_in")
        return redirect("/account")
    auth._sign_in(user, member.organization_id, "signed_in")
    return redirect("/")


def _link(user, identity, language, issued):
    if (not current_flow(user, issued)
            or OIDCIdentity.query.filter_by(user_id=user.id, provider=identity["provider"]).first()):
        return _failure(language)
    return auth.begin_oidc_link(user, identity)


@bp.get("/<provider>/callback")
@limiter.limit("20 per minute")
def callback(provider):
    if current_user.is_authenticated:
        return redirect("/")
    flow = session.pop("oidc_flow", {})
    language = flow.get("language", request_language())
    state = request.args.get("state", "")
    code = request.args.get("code", "")
    if (provider not in enabled_providers() or provider != flow.get("provider")
            or not 0 <= time.time() - flow["issued"] < _TTL
            or not state.isascii() or not hmac.compare_digest(state, flow["state"])
            or "error" in request.args or not code or len(code) > 8192
            or any(len(request.args.getlist(k)) != 1 for k in ("state", "code"))):
        return _failure(language)
    try:
        identity, claims = _authenticate(provider, code, flow)
    except (OAuthError, JoseError, requests.RequestException, ValueError, TypeError, KeyError):
        # OAuth responses can contain personal data, codes or tokens.
        return _failure(language)
    link = OIDCIdentity.query.filter_by(**identity).first()
    if link:
        return _returning_user(link, language, flow["issued"])
    suggested = claims.get("email") or claims.get("preferred_username")
    if isinstance(suggested, str) and auth.reserved_address(suggested.strip()):
        return _failure(language)
    try:
        address = email(suggested).lower()
    except ValueError:
        address = ""
    if address and auth.reserved_address(address):
        return _failure(language)
    # Microsoft email and preferred_username are display hints. Even Google
    # cannot vouch for continued ownership of third-party mailboxes.
    trusted = bool(provider == "google" and claims.get("email") and claims.get("email_verified") is True
                   and address and (address.endswith("@gmail.com") or claims.get("hd")))
    if address:
        user = locked_account(email=address)
        if user:
            return _link(user, identity, language, flow["issued"])
    name = claims.get("name")
    session["oidc_registration"] = {
        "identity": identity, "email": address, "trusted": trusted, "issued": flow["issued"],
        "name": name[:160] if isinstance(name, str) else "",
    }
    return redirect(url_for("oidc.complete", lang=language))


@bp.route("/complete", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def complete():
    if current_user.is_authenticated:
        return redirect("/")
    pending = session.get("oidc_registration")
    language = request_language()
    if (not pending or not 0 <= time.time() - pending["issued"] < _TTL
            or pending["identity"]["provider"] not in enabled_providers()):
        session.pop("oidc_registration", None)
        return _failure(language)
    if request.method == "POST":
        identity = pending["identity"]
        try:
            address = pending["email"] if pending["trusted"] else email(request.form.get("email")).lower()
            name = text(request.form.get("name"), "name", required=True)
            company = text(request.form.get("company"), "company", required=True)
            country = business_country(request.form.get("country", "CH"))
            decision = auth.agreements.proof(request.form)
        except ValueError as error:
            flash(str(error), "error")
        else:
            session.pop("oidc_registration", None)
            if auth.reserved_address(address) or OIDCIdentity.query.filter_by(**identity).first():
                return _failure(language)
            user = locked_account(email=address)
            if user:
                return _link(user, identity, language, pending["issued"])
            register = auth.finish_oidc_registration if pending["trusted"] else auth.begin_oidc_registration
            return register(name, company, address, identity, country, decision)
    return render_template("oidc_complete.html", pending=pending), 422 if request.method == "POST" else 200
