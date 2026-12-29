"""The normal workspace password can only be replaced by an eligible mailbox holder."""
from datetime import timedelta
import re
from threading import Event

from playwright.sync_api import expect
from app.agreements import edition
import pytest

from app import create_app, verification
from app.extensions import db
from app.models import AdminOwner, EmailChallenge, User, utcnow
from app.services import new_business


ADDRESS = "member@studio.test"
PASSWORD = "previous-password"
NEW = "replacement-password"
SEND = "/forgot-password?lang=de"
CHANGE = "/reset-password?lang=de"


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    app = create_app({
        "TESTING": True, "WTF_CSRF_ENABLED": False, "SECRET_KEY": "temporary-recovery",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'reset.db'}",
        "RATELIMIT_ENABLED": True, "RATELIMIT_STORAGE_URI": "memory://",
        "ADMIN_EMAIL": ADDRESS, "SMTP_HOST": None, "DEMO_MODE": False,
    })
    with app.app_context():
        db.create_all()
        new_business("Jean", "Studio", ADDRESS, PASSWORD)
        db.session.add(AdminOwner(id=1, owner_digest="owner", password_hash="separate",
                                  encrypted_totp="authenticator", last_step=1, recovery_digests=["digest"]))
        db.session.commit()

    outbox, jobs = [], []
    submit = verification._reset_workers.submit

    def watch(*args):
        job = submit(*args)
        jobs.append(job)
        return job

    def finish():
        while jobs:
            jobs.pop().result(timeout=10)

    monkeypatch.setattr(verification._reset_workers, "submit", watch)
    monkeypatch.setattr(verification, "_send_message", lambda *args: outbox.append(args) or True)
    yield app, outbox, finish
    finish()
    with app.app_context():
        db.engine.dispose()


def reset_request(client, address=ADDRESS):
    response = client.post(SEND, data={"email": address})
    assert response.status_code == 303 and response.location == CHANGE
    return client.get(response.location)


def confirm(client, code, password=NEW, repeat=NEW):
    return client.post(CHANGE, data={"code": code, "password": password, "confirm_password": repeat})


def test_change_requires_mail_proof_and_signs_out_every_workspace_session(recovery):
    app, outbox, finish = recovery
    logged_in, requesting, other = (app.test_client() for _ in range(3))
    assert logged_in.post("/login", data={"email": ADDRESS, "password": PASSWORD}).status_code == 302
    assert logged_in.get("/api/profile").status_code == 200
    page = reset_request(requesting, ADDRESS.upper())
    finish()
    recipient, subject, note = outbox[0]
    code = re.search(r"\b\d{8}\b", note)[0]
    assert recipient == ADDRESS and "Passwort" in subject
    assert code not in page.text and ADDRESS not in page.text
    with requesting.session_transaction() as browser:
        assert "mail_proof" not in browser and "reset_proof" in browser
        assert code not in str(browser) and ADDRESS not in str(browser)
        original_cookie = dict(browser)
    with app.app_context():
        challenge = EmailChallenge.query.one()
        assert challenge.code_digest != code and challenge.payload["action"] == "reset"
        assert challenge.id != original_cookie["reset_proof"]
        db.session.add(EmailChallenge(id="other", email=ADDRESS, attempts=5, code_digest="prior",
                       payload={"action": "link"}, sent_at=utcnow(), expires_at=utcnow() + timedelta(minutes=5)))
        db.session.commit()
    assert confirm(other, code).status_code == 422
    assert requesting.post("/verify-email", data={"code": code}).status_code == 422
    assert confirm(requesting, code, "short", "short").status_code == 422
    assert confirm(requesting, code, NEW, PASSWORD).status_code == 422
    assert logged_in.get("/api/profile").status_code == 200
    result = confirm(requesting, code)
    assert result.status_code == 303 and result.location == "/login?lang=de"
    assert "Passwort geändert" in requesting.get(result.location).text
    assert len(outbox) == 2 and all(s not in str(outbox[1]) for s in [PASSWORD, NEW, code])
    assert logged_in.get("/api/profile").status_code == requesting.get("/api/profile").status_code == 401
    with requesting.session_transaction() as browser:
        assert "reset_proof" not in browser and "_user_id" not in browser
    with app.app_context():
        user = User.query.one()
        assert user.auth_version == 1 and user.auth_changed_at and not EmailChallenge.query.count()
        admin = AdminOwner.query.one()
        assert (admin.password_hash, admin.encrypted_totp, admin.version) == ("separate", "authenticator", 1)
    with other.session_transaction() as state:
        state.update(original_cookie)
    assert confirm(other, code).status_code == 422
    assert requesting.post("/login", data={"email": ADDRESS, "password": PASSWORD}).status_code == 401
    assert requesting.post("/login", data={"email": ADDRESS, "password": NEW}).status_code == 302
    assert requesting.get("/api/profile").status_code == 200


def test_neutral_response_ignores_unavailable_and_reserved_accounts(recovery):
    app, outbox, finish = recovery
    with app.app_context():
        for address, fields in [
            ("disabled@example.test", {"disabled_at": utcnow()}),
            ("unverified@example.test", {"email_verified_at": None}),
            ("provider@example.test", {"password_hash": ""}),
            ("demo@joju.test", {}),
        ]:
            values = {"password_hash": "stub", "email_verified_at": utcnow(), **fields}
            db.session.add(User(name="Example", email=address, **values))
        db.session.commit()
    pages = [reset_request(app.test_client(), address) for address in [
        "unknown@example.test", "disabled@example.test", "unverified@example.test", "provider@example.test",
        "demo@joju.test", ADDRESS, ADDRESS.upper(),
    ]]
    finish()
    assert len(outbox) == 1 and outbox[0][0] == ADDRESS
    assert {p.status_code for p in pages} == {200}
    # CSRF values are intentionally unique per browser.
    assert len({re.sub(r'name="csrf_token" value="[^"]*"', "", p.text) for p in pages}) == 1


@pytest.mark.parametrize("failure", ["expired", "attempts", "suspended", "version", "delivery"])
def test_failed_or_stale_proof_cannot_change_password(recovery, monkeypatch, failure):
    app, _, finish = recovery
    client = app.test_client()
    monkeypatch.setattr(verification, "_new_code", lambda: "01234567")
    if failure == "delivery":
        monkeypatch.setattr(verification, "_send_message", lambda *_: False)
    reset_request(client)
    finish()
    with app.app_context():
        if failure == "expired":
            EmailChallenge.query.one().expires_at = utcnow() - timedelta(seconds=1)
        if failure == "suspended":
            User.query.one().disabled_at = utcnow()
        if failure == "version":
            User.query.one().auth_version += 1
        db.session.commit()
    if failure == "attempts":
        for _ in range(5):
            assert confirm(client, "00000000").status_code == 422
    assert confirm(client, "01234567").status_code == 422
    with app.app_context():
        assert User.query.one().check_password(PASSWORD)
        assert not EmailChallenge.query.count()


def test_reset_cannot_claim_signup_and_no_delivery_delay(recovery, monkeypatch):
    app, outbox, finish = recovery
    client = app.test_client()
    page = client.post("/register", data={"accept_terms": edition(), "email": "new@studio.test", "password": PASSWORD,
                                        "name": "Ada", "company": "Studio"})
    signup_code = re.search(r"\b\d{8}\b", outbox[0][2])[0]
    assert confirm(client, signup_code).status_code == 422
    assert client.post(page.location, data={"code": signup_code}).location == "/settings"
    release, started = Event(), Event()

    def slow_mail(*args):
        started.set()
        return release.wait(timeout=5)

    monkeypatch.setattr(verification, "_send_message", slow_mail)
    try:
        reset_request(app.test_client())
        assert started.wait(timeout=3)
        with app.app_context():
            assert not EmailChallenge.query.count()
    finally:
        release.set()
        finish()
    with app.app_context():
        assert EmailChallenge.query.one().payload["action"] == "reset"


def test_public_reset_locales_and_csrf(recovery):
    app, _, _ = recovery
    app.config["WTF_CSRF_ENABLED"] = True
    client = app.test_client()
    assert client.post(SEND, data={"email": ADDRESS}).status_code == confirm(client, "00000000").status_code == 400
    for lang, label in [("en", "Forgot password?"), ("de", "Passwort vergessen?"),
                        ("fr", "Mot de passe oublié ?"), ("it", "Password dimenticata?")]:
        assert label in client.get("/login?lang=" + lang).text
        for url in ("/forgot-password", "/reset-password"):
            response = client.get(f"{url}?lang={lang}")
            assert response.status_code == 200 and "noindex" in response.headers["X-Robots-Tag"]
            assert 'name="csrf_token"' in response.text


def test_mobile_recovery_navigation(page, live_url):
    page.set_viewport_size({"width": 320, "height": 740})
    page.goto(live_url + "/login?lang=de")
    page.get_by_role("link", name="Passwort vergessen?").click()
    page.locator('input[name=email]').fill("unknown@example.test")
    page.get_by_role("button", name="Code anfordern").click()
    expect(page.locator('input[name="code"]')).to_be_visible()
    expect(page.locator('input[autocomplete="new-password"]')).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("link", name="Zurück zur Anmeldung").click()
    expect(page).to_have_url(live_url + "/login?lang=de")
