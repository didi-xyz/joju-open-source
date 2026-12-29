"""Use locally signed ID tokens and mock only the network and mail delivery."""

from base64 import urlsafe_b64encode
from hashlib import sha256
import json
import time
from urllib.parse import parse_qs, urlsplit

from joserfc import jwt
from joserfc.jwk import RSAKey
from app.agreements import Acceptance, edition
import pytest
import requests

from app import create_app, verification
from app.extensions import db
from app.models import OIDCIdentity, Organization, User, utcnow
from app.services import new_business
from app.suspension import set_suspended

TENANT = "11111111-1111-4111-8111-111111111111"
ISSUER = "https://login.microsoftonline.com/{tenantid}/v2.0"
PROFILE = {"accept_terms": edition(), "name": "Test Person", "company": "Test Studio", "email": "test@example.org"}


@pytest.fixture(scope="module")
def key():
    return RSAKey.generate_key(parameters={"kid": "test-key"})


@pytest.fixture
def client(monkeypatch):
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False,
        "WTF_CSRF_ENABLED": False, "PUBLIC_URL": "https://billing.example.org", "SECRET_KEY": "test-secret",
        "GOOGLE_CLIENT_ID": "google-id", "GOOGLE_CLIENT_SECRET": "google-secret",
        "MICROSOFT_CLIENT_ID": "microsoft-id", "MICROSOFT_CLIENT_SECRET": "microsoft-secret",
    })
    inbox = {}

    def deliver(address, code, language):
        inbox[address] = code
        return True

    def fail_request(*args, **kwargs):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(verification, "send_code", deliver)
    monkeypatch.setattr(requests.Session, "send", fail_request)
    with app.app_context():
        db.create_all()
        browser = app.test_client()
        browser.inbox = inbox
        yield browser
        db.session.remove()
        db.engine.dispose()


def start(client, provider):
    url = urlsplit(client.get(f"/auth/{provider}?lang=fr").location)
    expected = "accounts.google.com" if provider == "google" else "login.microsoftonline.com"
    assert url.scheme == "https" and url.hostname == expected and "secret" not in url.query
    params = {name: values[0] for name, values in parse_qs(url.query).items()}
    assert params["redirect_uri"] == f"https://billing.example.org/auth/{provider}/callback"
    assert params["scope"] == "openid email profile" and params["response_type"] == "code"
    assert params["code_challenge_method"] == "S256" and "code_verifier" not in params
    assert params["state"] and params["nonce"] and params["state"] != params["nonce"]
    return params


def authorize(client, key, monkeypatch, provider="google", *, key_issuer=ISSUER, forged=False, **changes):
    params = start(client, provider)
    microsoft = provider == "microsoft"
    now = int(time.time())
    claims = {
        "iss": ISSUER.format(tenantid=TENANT) if microsoft else "https://accounts.google.com",
        "tid": TENANT, "sub": "subject-one", "iat": now, "exp": now + 900,
        "aud": provider + "-id", "nonce": params["nonce"], "name": "Test Person",
        "email": PROFILE["email"] if microsoft else "example@gmail.com", "email_verified": True,
        **changes,
    }
    public = key.as_dict(private=False)
    if microsoft:
        public["issuer"] = key_issuer
    signing_key = RSAKey.generate_key() if forged else key
    token = jwt.encode({"alg": "RS256", "kid": public["kid"]}, claims, signing_key)

    def respond(self, request, **kwargs):
        assert kwargs["timeout"] and not kwargs["allow_redirects"]
        if request.method == "POST":
            assert request.url == ("https://login.microsoftonline.com/common/oauth2/v2.0/token"
                                   if microsoft else "https://oauth2.googleapis.com/token")
            body = parse_qs(request.body)
            assert body["code"] == ["sample"] and body["grant_type"] == ["authorization_code"]
            assert body["client_secret"] == [provider + "-secret"]
            assert body["redirect_uri"] == [params["redirect_uri"]]
            verifier_hash = sha256(body["code_verifier"][0].encode()).digest()
            assert params["code_challenge"] == urlsafe_b64encode(verifier_hash).decode().rstrip("=")
            result = {"access_token": "temporary", "id_token": token, "token_type": "Bearer"}
        else:
            assert request.url == ("https://login.microsoftonline.com/common/discovery/v2.0/keys"
                                   if microsoft else "https://www.googleapis.com/oauth2/v3/certs")
            result = {"keys": [public]}
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(result).encode()
        return response

    with monkeypatch.context() as patch:
        patch.setattr(requests.Session, "send", respond)
        result = client.get(f"/auth/{provider}/callback", query_string={"state": params["state"], "code": "sample"})
    with client.session_transaction() as state:
        assert "oidc_flow" not in state and token not in str(state) and "temporary" not in str(state)
    return result


def test_google_registration_and_returning_login(client, key, monkeypatch):
    response = authorize(client, key, monkeypatch)
    assert response.location == "/auth/complete?lang=fr"
    form = client.get(response.location).text
    assert "example@gmail.com" in form and 'name="country"' in form and "Suisse" in form
    assert not User.query.count()
    assert client.post(response.location, data={**PROFILE, "accept_terms": ""}).status_code == 422
    assert not Acceptance.query.count() and not User.query.count()
    # A submitted replacement address must never inherit Google's assurance.
    assert client.post(response.location, data={**PROFILE, "country": "DE"}).status_code == 302
    assert client.get("/api/profile").json["country"] == "DE"
    user = User.query.one()
    assert user.email == "example@gmail.com" and user.email_verified_at and not client.inbox
    assert Acceptance.query.one().user_id == user.id and Acceptance.query.one().dpa_version
    assert OIDCIdentity.query.one().subject == "subject-one"
    client.post("/logout")
    assert authorize(client, key, monkeypatch, email="later@example.org").location == "/"
    with client.session_transaction() as state:
        assert state["_user_id"] == str(user.id)
    assert User.query.one().email == "example@gmail.com"
    client.post("/logout")
    assert authorize(client, key, monkeypatch, sub="other-subject").location.startswith("/login")
    assert Acceptance.query.one().user_id == user.id and Acceptance.query.one().dpa_version
    assert OIDCIdentity.query.one().subject == "subject-one"


@pytest.mark.parametrize("provider", ["microsoft", "google"])
def test_untrusted_email_needs_code(client, key, monkeypatch, provider):
    result = authorize(client, key, monkeypatch, provider, email=PROFILE["email"])
    assert result.location == "/auth/complete?lang=fr"
    verify = client.post(result.location, data={**PROFILE, "country": "AT"})
    assert verify.location.startswith("/verify-email")
    assert not User.query.count() and not OIDCIdentity.query.count()
    client.post(verify.location, data={"code": client.inbox[PROFILE["email"]]})
    assert client.get("/api/profile").json["country"] == "AT"
    assert User.query.one().email_verified_at
    link = OIDCIdentity.query.one()
    assert link.provider == provider
    if provider == "microsoft":
        assert link.issuer == ISSUER.format(tenantid=TENANT)


def test_existing_email_always_requires_mailbox_proof(client, key, monkeypatch):
    owner, _ = new_business("Original Name", "Existing business", "example@gmail.com", "test-pass-123")
    owner.email_verified_at = utcnow()
    db.session.commit()
    result = authorize(client, key, monkeypatch)
    assert result.location.startswith("/verify-email")
    assert not OIDCIdentity.query.count()
    with client.session_transaction() as state:
        assert "_user_id" not in state
    client.post(result.location, data={"code": client.inbox[owner.email]})
    assert OIDCIdentity.query.one().user_id == owner.id
    assert Organization.query.one().name == "Existing business"
    assert User.query.one().check_password("test-pass-123")


@pytest.mark.parametrize("provider,changes", [
    ("google", {"forged": True}),
    ("google", {"nonce": "different"}),
    ("google", {"iss": "https://invalid.example.org"}),
    ("google", {"aud": "unrelated", "azp": "google-id"}),
    ("google", {"exp": 1}),
    ("google", {"email": "demo@joju.test"}),
    ("microsoft", {"email": "example@demo.joju.invalid"}),
    ("microsoft", {"tid": "not-a-tenant"}),
    ("microsoft", {"key_issuer": ISSUER.format(tenantid="22222222-2222-4222-8222-222222222222")}),
    ("microsoft", {"iss": "https://login.microsoftonline.com/common/v2.0"}),
])
def test_invalid_tokens_do_not_create_sessions_or_users(client, key, monkeypatch, provider, changes):
    assert authorize(client, key, monkeypatch, provider, **changes).location.startswith("/login")
    assert not User.query.count() and not client.inbox
    with client.session_transaction() as state:
        assert "_user_id" not in state and "oidc_registration" not in state


def test_suspended_account_cannot_link_or_reuse_an_oidc_flow(client, key, monkeypatch):
    user, _ = new_business("Existing", "Studio", "example@gmail.com", "google-pass-123")
    db.session.commit()
    verify = authorize(client, key, monkeypatch)
    assert verify.location.startswith("/verify-email")
    code = client.inbox.pop(user.email)
    set_suspended(user, True)
    db.session.commit()
    assert authorize(client, key, monkeypatch).location.startswith("/login")
    assert not client.inbox
    set_suspended(user, False)
    db.session.commit()
    assert client.post(verify.location, data={"code": code}).status_code == 422
    assert not OIDCIdentity.query.count()
    verify = authorize(client, key, monkeypatch)
    client.post(verify.location, data={"code": client.inbox.pop(user.email)})
    link = OIDCIdentity.query.one()
    identity = {"provider": link.provider, "issuer": link.issuer, "subject": link.subject}
    client.post("/logout")
    params = start(client, "google")
    set_suspended(user, True)
    db.session.commit()
    set_suspended(user, False)
    db.session.commit()
    with monkeypatch.context() as patch:
        patch.setattr("app.oidc._authenticate", lambda *_: (identity, {}))
        outcome = client.get("/auth/google/callback", query_string={"state": params["state"], "code": "sample"})
    assert outcome.location.startswith("/login")
    set_suspended(user, True)
    db.session.commit()
    assert authorize(client, key, monkeypatch, email="new@example.org").location.startswith("/login")
    assert not client.inbox and User.query.count() == 1
    set_suspended(user, False)
    db.session.commit()
    assert authorize(client, key, monkeypatch).location == "/"


def test_suspension_invalidates_pending_microsoft_completion(client, key, monkeypatch):
    user, _ = new_business("Existing", "Studio", PROFILE["email"], "microsoft-pass-123")
    db.session.commit()
    pending = authorize(client, key, monkeypatch, "microsoft", email="different@example.test")
    assert pending.location.startswith("/auth/complete")
    set_suspended(user, True)
    db.session.commit()
    set_suspended(user, False)
    db.session.commit()
    assert client.post(pending.location, data=PROFILE).location.startswith("/login")
    assert not client.inbox and not OIDCIdentity.query.count()


def test_disabled_provider_and_invalid_callbacks_never_exchange_codes(client):
    client.application.config["MICROSOFT_CLIENT_SECRET"] = ""
    for path in ("/login?lang=de", "/register?lang=de"):
        page = client.get(path).data
        assert b"/auth/google?lang=de" in page and b"/auth/microsoft" not in page
    assert client.get("/auth/microsoft").status_code == 404
    assert client.get("/auth/unknown").status_code == 404
    params = start(client, "google")
    callback = "/auth/google/callback?code=sample&state="
    assert client.get(callback + "wrong").location.startswith("/login")
    assert client.get(callback + params["state"]).location.startswith("/login")
    params = start(client, "google")
    with client.session_transaction() as state:
        state["oidc_flow"] = {**state["oidc_flow"], "issued": time.time() - 601}
    assert client.get(callback + params["state"]).location.startswith("/login")
    assert client.get("/auth/complete").location.startswith("/login")


def test_provider_mixup_cancellation_and_timeout(client, monkeypatch):
    state = start(client, "google")["state"]
    response = client.get(f"/auth/microsoft/callback?code=sample&state={state}")
    assert response.location.startswith("/login")
    state = start(client, "google")["state"]
    response = client.get(f"/auth/google/callback?error=access_denied&state={state}")
    assert response.location.startswith("/login")

    def timeout(*args, **kwargs):
        raise requests.Timeout("Private details from OAuth")

    monkeypatch.setattr(requests.Session, "send", timeout)
    state = start(client, "microsoft")["state"]
    response = client.get(f"/auth/microsoft/callback?code=sample&state={state}")
    assert response.location == "/login?lang=fr"
    assert b"Private details" not in client.get(response.location).data
    assert not User.query.count() and not client.inbox


def test_workspace_google_address_and_expired_confirmation(client, key, monkeypatch):
    result = authorize(client, key, monkeypatch, email=PROFILE["email"], hd="example.org")
    with client.session_transaction() as state:
        assert state["oidc_registration"]["trusted"]
        state["oidc_registration"] = {**state["oidc_registration"], "issued": time.time() - 601}
    assert client.post(result.location, data=PROFILE).location.startswith("/login")
    assert not User.query.count() and not client.inbox


def test_completion_requires_valid_csrf(client, key, monkeypatch):
    client.application.config["WTF_CSRF_ENABLED"] = True
    result = authorize(client, key, monkeypatch)
    assert client.post(result.location, data=PROFILE).status_code == 400
    assert not User.query.count() and not client.inbox
