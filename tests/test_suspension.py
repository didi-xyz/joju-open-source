"""Account-level suspension is independent of company-level access grants."""

from urllib.parse import urlsplit

from app.agreements import edition
import pytest

from app import create_app, verification
from app.extensions import db
from app.integrations import ApiKey
from app.invitations import BookkeeperInvitation
from app.models import EmailChallenge, Invoice, Membership, User
from app.services import new_business
from app.suspension import set_suspended


LOGIN = {"email": "target@example.test", "password": "example-password"}


@pytest.fixture
def workspace(monkeypatch):
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": "sqlite://",
                      "SECRET_KEY": "suspension-test", "RATELIMIT_ENABLED": False,
                      "SMTP_HOST": None, "DEMO_MODE": False, "PUBLIC_URL": "https://billing.example.org"})
    letters = []
    monkeypatch.setattr(verification, "send_code", lambda *args: letters.append(args) or True)
    with app.app_context():
        db.create_all()
        for name in ("target", "other", "third"):
            new_business(name, name, f"{name}@example.test", LOGIN["password"])
        db.session.commit()
    yield app, letters
    with app.app_context():
        db.engine.dispose()


def toggle(app, disabled):
    with app.app_context():
        user = User.query.filter_by(email=LOGIN["email"]).with_for_update().one()
        result = set_suspended(user, disabled)
        db.session.commit()
        return result


def login(app, name):
    client = app.test_client()
    assert client.post("/login", data={**LOGIN, "email": f"{name}@example.test"}).location == "/"
    return client


def invite(client, email):
    response = client.post("/settings/access", json={"email": email, "role": "owner"})
    assert response.status_code == 201
    return urlsplit(response.json["link"]).fragment


def key(client):
    response = client.post("/api/settings/keys", json={"name": "Local test"})
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json["secret"]}


def test_suspension_revokes_keys_grants_and_sessions_across_companies(workspace):
    app, letters = workspace
    user, other, third, guest = login(app, "target"), login(app, "other"), login(app, "third"), app.test_client()
    first = key(user)
    doc = user.post("/api/invoices", json={"client_id": "keep-forever"}).json
    accepted = invite(other, LOGIN["email"])
    assert user.post("/invite/accept", json={"token": accepted}).status_code == 200
    second, unaffected = key(user), key(other)
    with user.session_transaction() as state:
        original = dict(state)
    pending = invite(user, "new@example.test")
    incoming = invite(third, LOGIN["email"])
    waiting = guest.post("/invite/accept", json={
        "token": pending, "accept_terms": edition(False), "name": "New", "password": "pending-password",
    }).json["url"]
    code = letters[-1][1]
    assert toggle(app, True) == {"revoked_keys": 2, "revoked_invitations": 2, "revoked_challenges": 1}
    assert not any(toggle(app, True).values())
    assert user.get("/api/profile").status_code == 401
    assert user.post("/workspaces/1/switch").location == "/login"
    assert user.post("/login", data=LOGIN).status_code == 401
    assert user.post("/register", data={**LOGIN, "name": "New", "company": "New"}).status_code == 422
    assert third.post("/settings/access", json={"email": LOGIN["email"]}).status_code == 409
    assert guest.post("/invite/check", json={"token": pending}).status_code == 410
    assert guest.post("/invite/accept", json={"token": incoming, "password": LOGIN["password"]}).status_code == 410
    assert guest.post(waiting, data={"code": code}).status_code == 422
    assert len(letters) == 1
    for bearer in (first, second):
        assert guest.get("/api/v1/invoices/1", headers=bearer).status_code == 401
    assert guest.get("/api/v1/invoices/1", headers=unaffected).status_code == 404
    assert not any(toggle(app, False).values())
    # Replay the original cookie, including the pre-versioned session format.
    for stale in (original, {k: v for k, v in original.items() if k != "auth_version"}):
        with user.session_transaction() as state:
            state.update(stale)
        assert user.post("/workspaces/1/switch").location == "/login"
        assert user.get("/api/profile").status_code == 401
    assert guest.post("/invite/check", json={"token": incoming}).status_code == 410
    assert guest.get("/api/v1/invoices/1", headers=first).status_code == 401
    assert user.post("/login", data=LOGIN).location == "/"
    assert user.get(f'/api/invoices/{doc["id"]}').status_code == 200
    assert user.post("/workspaces/2/switch").status_code == 302
    assert user.get("/api/profile").json["name"] == "other"
    with app.app_context():
        assert User.query.count() == 3 and Membership.query.count() == 4
        assert Invoice.query.count() == 1
        assert BookkeeperInvitation.query.filter_by(revoked_at=None).one().accepted_at


def test_disable_and_enable_burn_password_proofs_and_stale_proof_payloads(workspace):
    app, letters = workspace
    with app.app_context():
        User.query.filter_by(email=LOGIN["email"]).one().email_verified_at = None
        db.session.commit()
    client = app.test_client()
    path = client.post("/login", data=LOGIN).location
    assert path.startswith("/verify-email")
    with app.app_context():
        stale = EmailChallenge.query.one().payload
    assert toggle(app, True)["revoked_challenges"] == 1
    assert client.post("/login", data=LOGIN).status_code == 401
    client.post("/verify-email/resend")
    assert len(letters) == 1
    toggle(app, False)
    assert client.post(path, data={"code": letters[0][1]}).status_code == 422
    # A proof claimed immediately before the status change must fail too.
    from app.auth import _finish_proof
    with app.test_request_context("/verify-email"):
        assert _finish_proof(LOGIN["email"], stale) is None
    assert client.get("/api/profile").status_code == 401
    assert client.post("/login", data=LOGIN).location.startswith("/verify-email")
    assert client.post(path, data={"code": letters[-1][1]}).location == "/"


def test_account_change_can_be_rolled_back_and_company_owners_cannot_set_status(workspace):
    app, _ = workspace
    user = login(app, "target")
    key(user)
    token = invite(user, "pending@example.test")
    with app.app_context():
        record = User.query.filter_by(email=LOGIN["email"]).with_for_update().one()
        before = record.auth_version
        set_suspended(record, True)
        db.session.rollback()
        assert record.disabled_at is None and record.auth_version == before
        assert ApiKey.query.one().revoked_at is None
    assert user.post("/invite/check", json={"token": token}).status_code == 200
    user.put("/api/profile", json={"disabled_at": "2026-01-01", "auth_version": 7})
    with app.app_context():
        record = User.query.filter_by(email=LOGIN["email"]).one()
        assert record.disabled_at is None and record.auth_version == before
