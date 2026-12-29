"""Mailbox ownership across signup, old sessions, resends and invitations."""
from datetime import timedelta
import re
from unittest.mock import patch
from urllib.parse import urlsplit

from app.agreements import edition
import pytest

from app import create_app, verification
from app.extensions import db
from app.models import EmailChallenge, Organization, User, utcnow
from app.presence import public_views
from app.services import new_business


SIGNUP = {"name": "Ada", "company": "Studio", "email": "ada@studio.test", "password": "secret-not-stored"}


@pytest.fixture
def mailbox(monkeypatch):
    app = create_app({
        "TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "RATELIMIT_ENABLED": True, "RATELIMIT_STORAGE_URI": "memory://", "SECRET_KEY": "test-mail",
        "SMTP_HOST": None, "PUBLIC_URL": "https://billing.example.org", "DEMO_MODE": False,
    })
    with app.app_context():
        db.create_all()
    letters = []
    monkeypatch.setattr(verification, "send_code", lambda *args: letters.append(args) or True)
    yield app, letters
    with app.app_context():
        db.engine.dispose()


def test_signup_waits_for_mail_and_binds_code_to_browser(mailbox):
    app, letters = mailbox
    owner, stranger = app.test_client(), app.test_client()
    response = owner.post("/register?lang=de", data={**SIGNUP, "accept_terms": edition()})
    assert response.location == "/verify-email?lang=de"
    assert owner.get("/api/profile").status_code == 401
    address, code, lang = letters[0]
    assert address == SIGNUP["email"] and lang == "de" and re.fullmatch(r"[0-9]{8}", code)
    page = owner.get(response.location)
    assert "Bestätigungscode" in page.text and code not in page.text
    assert stranger.post(response.location, data={"code": code}).status_code == 422
    assert stranger.post("/login", data=SIGNUP).status_code == 401
    with owner.session_transaction() as state:
        assert "_user_id" not in state and SIGNUP["password"] not in str(state)
        handle = state["mail_proof"]
    with app.app_context():
        assert User.query.count() == Organization.query.count() == 0
        assert public_views()["actions"]["signup"]["today"] == 0
        row = EmailChallenge.query.one()
        assert row.id != handle and SIGNUP["password"] not in str(row.payload) and row.code_digest != code
    verified = owner.post(response.location, data={"code": code})
    assert verified.location == "/settings"
    assert owner.get("/api/profile").json["language"] == "de"
    with app.app_context():
        assert User.query.one().email_verified_at and not EmailChallenge.query.count()
    with stranger.session_transaction() as state:
        state["mail_proof"] = handle
    assert stranger.post(response.location, data={"code": code}).status_code == 422
    assert stranger.get("/api/profile").status_code == 401
    assert owner.post("/logout").status_code == 302
    assert owner.post("/login", data=SIGNUP).location == "/" and len(letters) == 1
    with app.app_context():
        assert public_views()["actions"]["signup"]["today"] == 1


def test_failed_attempt_limit_and_expiry(mailbox):
    app, letters = mailbox
    client = app.test_client()
    path = client.post("/register", data={**SIGNUP, "accept_terms": edition()}).location
    for _ in range(5):
        assert client.post(path, data={"code": "invalid"}).status_code == 422
    assert client.post(path, data={"code": letters[0][1]}).status_code == 422
    assert client.get("/api/profile").status_code == 401
    client.post("/register", data={**SIGNUP, "accept_terms": edition()})
    with app.app_context():
        EmailChallenge.query.update({"expires_at": utcnow() - timedelta(minutes=1)})
        db.session.commit()
    assert client.post(path, data={"code": letters[-1][1]}).status_code == 422
    assert client.get("/api/profile").status_code == 401


def test_resend_rotates_proof_after_cooldown(mailbox, monkeypatch):
    app, letters = mailbox
    codes = iter(["00000012", "00000013"])
    monkeypatch.setattr(verification, "_new_code", lambda: next(codes))
    client = app.test_client()
    path = client.post("/register", data={**SIGNUP, "accept_terms": edition()}).location
    client.post("/verify-email/resend")
    assert len(letters) == 1
    with app.app_context():
        EmailChallenge.query.one().sent_at = utcnow() - timedelta(minutes=2)
        db.session.commit()
    client.post("/verify-email/resend")
    assert len(letters) == 2
    assert client.post(path, data={"code": "00000012"}).status_code == 422
    assert client.post(path, data={"code": "00000013"}).location == "/settings"


def test_smtp_failure_fails_closed(mailbox, monkeypatch):
    app, _ = mailbox
    monkeypatch.setattr(verification, "_new_code", lambda: "12345678")
    monkeypatch.setattr(verification, "send_code", lambda *_: False)
    client = app.test_client()
    path = client.post("/register", data={**SIGNUP, "accept_terms": edition()}).location
    assert "couldn’t send" in client.get(path).text
    assert client.post(path, data={"code": "12345678"}).status_code == 422
    assert client.get("/api/profile").status_code == 401


def test_old_account_must_prove_ownership_and_cannot_enter_via_old_session(mailbox):
    app, letters = mailbox
    client = app.test_client()
    with app.app_context():
        user, oid = new_business(**SIGNUP)
        user.email_verified_at = None
        db.session.commit()
        uid = str(user.id)
    with client.session_transaction() as state:
        state["_user_id"] = uid
        state["organization_id"] = oid
    assert client.get("/api/profile").status_code == 401
    assert client.post("/login", data={**SIGNUP, "password": "wrong"}).status_code == 401
    assert not letters
    path = client.post("/login", data=SIGNUP).location
    assert path.startswith("/verify-email") and client.get("/api/profile").status_code == 401
    assert client.post(path, data={"code": letters[0][1]}).location == "/"
    assert client.get("/api/profile").status_code == 200


def test_revocation_while_waiting_for_invitation_code(mailbox):
    app, letters = mailbox
    owner, guest = app.test_client(), app.test_client()
    with app.app_context():
        new_business(**SIGNUP)
        db.session.commit()
    owner.post("/login", data=SIGNUP)
    invite = owner.post("/settings/access", json={"email": "staff@studio.test"}).json
    path = guest.post("/invite/accept", json={"token": urlsplit(invite["link"]).fragment,
        "accept_terms": edition(False), "name": "Staff", "password": "employee-offer"}).json["url"]
    assert path.startswith("/verify-email") and letters[0][0] == "staff@studio.test"
    assert guest.get("/api/profile").status_code == 401
    assert owner.post(f"/settings/access/{invite['members'][0]['id']}/revoke").status_code == 200
    assert guest.post(path, data={"code": letters[0][1]}).location.startswith("/login")
    assert guest.get("/api/profile").status_code == 401
    with app.app_context():
        assert User.query.count() == 1


def test_passwordless_invitee_can_verify_without_setting_password(mailbox):
    app, letters = mailbox
    with app.app_context():
        new_business(**SIGNUP)
        new_business("Social user", "My Studio", "staff@studio.test", None, password_hash="")
        db.session.commit()
    owner, guest = app.test_client(), app.test_client()
    owner.post("/login", data=SIGNUP)
    invite = owner.post("/settings/access", json={"email": "staff@studio.test"}).json
    token = urlsplit(invite["link"]).fragment
    assert guest.post("/invite/check", json={"token": token}).json["mode"] == "code"
    path = guest.post("/invite/accept", json={"token": token}).json["url"]
    assert guest.get("/api/profile").status_code == 401
    assert guest.post(path, data={"code": letters[0][1]}).location == "/statistics"
    assert guest.get("/api/profile").json["role"] == "viewer"
    with app.app_context():
        assert User.query.filter_by(email="staff@studio.test").one().password_hash == ""


def test_mail_delivery_uses_tls_and_localized_body():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SMTP_HOST": "smtp.test",
        "SMTP_SSL": True, "SMTP_PORT": 465, "SMTP_FROM": "Joju <accounts@example.test>",
        "PUBLIC_URL": "https://business.example.org",
        "SMTP_USERNAME": "sender", "SMTP_PASSWORD": "secret"})
    with app.app_context(), patch("app.verification.smtplib.SMTP_SSL") as connect:
        assert verification.send_code(SIGNUP["email"], "01234567", "fr")
        smtp = connect.return_value.__enter__.return_value
        smtp.login.assert_called_once_with("sender", "secret")
        message = smtp.send_message.call_args.args[0]
        assert "vérification" in message["Subject"] and "01234567" not in message["Subject"]
        assert "01234567" in message.get_content() and "10 minutes" in message.get_content()
        assert "https://business.example.org" in message.get_content()
        assert verification.send_code(SIGNUP["email"], "12345678", "en", admin=True)
        owner_body = smtp.send_message.call_args.args[0].get_content()
        assert "https://business.example.org/admin" in owner_body and "joju.invalid" not in owner_body
        smtp.send_message.side_effect = OSError
        assert not verification.send_code(SIGNUP["email"], "01234567", "it")
