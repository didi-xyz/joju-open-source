"""Owner access uses its own credentials, server-side state and one-time MFA."""
import re
from datetime import timedelta, timezone
from unittest.mock import patch

import pyotp
import pytest
from flask import session
from playwright.sync_api import expect
from threading import Thread
from werkzeug.serving import make_server

from admin_fixtures import ADMIN_PASSWORD, ADMIN_SECRET, install_admin, login_admin
from app import create_app
from app.admin import ABSOLUTE, IDLE, _active, _cipher, _secret, _session_digest
from app.extensions import db
from app.models import AdminEvent, AdminOwner, AdminSetup, User, utcnow
from app.services import new_business
from app.suspension import current_flow


EMAIL = "owner@example.test"
ORIGIN = "https://site.example.test"


@pytest.fixture
def site():
    app = create_app({
        "TESTING": True, "ADMIN_EMAIL": EMAIL, "SECRET_KEY": "owner-tests-only" * 3,
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "SMTP_HOST": None, "RATELIMIT_ENABLED": True,
        "RATELIMIT_STORAGE_URI": "memory://",
        "SESSION_COOKIE_SECURE": False, "WTF_CSRF_ENABLED": False, "DEMO_MODE": False,
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def auth(code, email=EMAIL, password=ADMIN_PASSWORD):
    return dict(email=email, password=password, code=code)


def new_password(code, password=ADMIN_PASSWORD):
    return dict(code=code, password=password, confirm_password=password)


def test_database_session_offset_does_not_change_deadlines(site):
    with site.test_request_context("/admin/", headers={"Cookie": "joju-owner=example"}):
        session["owner_binding"] = "test"
        now = utcnow().astimezone(timezone(timedelta(hours=2)))
        owner = AdminOwner(session_digest=_session_digest("example"), session_started=now, last_seen=now)
        assert _active(owner)
        owner.last_seen = now - IDLE
        assert not _active(owner)
        user = User(auth_changed_at=now)
        assert not current_flow(user, now.timestamp() - 1)
        assert current_flow(user, now.timestamp() + 1)


def test_setup_mail_rate_limit_applies_across_clients(site):
    with patch("app.verification.send_code", return_value=True) as mail:
        for n in range(6):
            response = site.test_client().post("/admin/setup", data={"email": EMAIL},
                environ_overrides={"REMOTE_ADDR": f"192.0.2.{n + 1}"})
            assert response.status_code == (303 if n < 5 else 429)
        assert mail.call_count == 5


def start(client, address=EMAIL, delivered=True):
    with patch("app.verification.send_code", return_value=delivered) as mail:
        response = client.post("/admin/setup", data={"email": address})
    assert response.location == "/admin/verify"
    if not mail.called:
        return None
    recipient, code, lang = mail.call_args.args
    assert recipient == EMAIL and lang == "en" and mail.call_args.kwargs == {"admin": True}
    return code


def step_two(client, code):
    response = client.post("/admin/verify", data={"code": code})
    assert response.location == "/admin/enroll"
    screen = client.get(response.location)
    assert "data:image/png;base64," in screen.text
    secret = re.search(r'owner-key">([A-Z2-7]+)</code>', screen.text)[1]
    assert secret not in str(screen.headers)
    return secret


def enroll(client):
    secret = step_two(client, start(client))
    code = pyotp.TOTP(secret).now()
    response = client.post("/admin/enroll", data=new_password(code))
    codes = re.findall(r"<li><code>(.*?)</code>", response.text)
    assert len(set(codes)) == 8 and response.status_code == 200
    assert secret not in str(response.headers) and codes[0] not in str(response.headers)
    return secret, code, codes


def duplicate(client, app):
    clone = app.test_client()
    for name in ("session", "joju-owner"):
        cookie = client.get_cookie(name)
        if cookie:
            clone.set_cookie(name, cookie.value)
    return clone


def test_owner_setup_is_exclusive_and_one_time(site):
    owner, stranger = site.test_client(), site.test_client()
    assert start(stranger, "somebody@example.test") is None
    code = start(owner, EMAIL.upper())
    with site.app_context():
        assert AdminOwner.query.count() == User.query.count() == 0
        assert not any(s.code_digest == code for s in AdminSetup.query)
    with owner.session_transaction() as data:
        assert code not in str(data)
    assert stranger.post("/admin/verify", data={"code": code}).location == "/admin/verify"
    assert stranger.get("/admin/enroll").location == "/admin/login"
    previous = duplicate(owner, site)
    secret = step_two(owner, code)
    assert previous.post("/admin/verify", data={"code": code}).status_code == 422
    assert owner.get("/admin/").location == "/admin/login"
    pin = pyotp.TOTP(secret).now()
    assert owner.post("/admin/enroll", data=new_password(pin, "weak")).location == "/admin/enroll"
    assert owner.post("/admin/enroll", data=new_password("invalid")).location == "/admin/enroll"
    enrolled = owner.post("/admin/enroll", data=new_password(pin))
    assert "Save your recovery codes" in enrolled.text
    assert owner.get("/admin/").status_code == 200
    assert owner.get("/api/profile").status_code == 401
    assert owner.get("/admin/enroll").location == "/admin/login"
    with patch("app.verification.send_code") as mail:
        assert stranger.post("/admin/setup", data={"email": EMAIL}).location == "/admin/login"
        mail.assert_not_called()
    with site.app_context():
        row = AdminOwner.query.one()
        assert secret not in row.encrypted_totp and ADMIN_PASSWORD not in row.password_hash
        assert not AdminSetup.query.count()
        assert all(value not in enrolled.text for value in row.recovery_digests)
    with owner.session_transaction() as state:
        assert not any(term in str(state) for term in (secret, ADMIN_PASSWORD, EMAIL))
    assert owner.post("/admin/logout").status_code == 303
    assert owner.post("/admin/login", data=auth(pin)).status_code == 401


def test_wrong_mail_delivery_expires_and_attempt_limit(site):
    client = site.test_client()
    code = start(client, delivered=False)
    assert client.post("/admin/verify", data={"code": code}).location == "/admin/verify"
    assert client.get("/admin/enroll").location == "/admin/login"
    code = start(client)
    for _ in range(5):
        client.post("/admin/verify", data={"code": "invalid"})
    assert client.post("/admin/verify", data={"code": code}).location == "/admin/login"
    code = start(client)
    with site.app_context():
        AdminSetup.query.update({"expires_at": utcnow() - timedelta(minutes=1)})
        db.session.commit()
    assert client.post("/admin/verify", data={"code": code}).status_code == 422
    assert client.get("/admin/enroll").location == "/admin/login"


def test_customer_account_with_same_email_has_no_owner_rights(site):
    with site.app_context():
        user, _ = new_business("Owner", "Workspace", EMAIL, ADMIN_PASSWORD)
        db.session.commit()
        uid = user.id
    install_admin(site)
    customer = site.test_client()
    assert customer.post("/login", data=auth("")).status_code == 302
    assert customer.get("/api/profile").json["role"] == "owner"
    assert customer.get("/admin/").location == "/admin/login"
    assert customer.get(f"/admin/users/{uid}").location == "/admin/login"
    assert customer.post(f"/admin/users/{uid}/suspension").status_code == 403
    assert customer.post("/admin/", data={"q": "owner"}).status_code == 403
    assert customer.post("/admin/security").status_code == 403
    assert customer.post("/admin/login", data=auth("")).status_code == 401
    pin = pyotp.TOTP(ADMIN_SECRET).now()
    assert customer.post("/admin/login", data=auth(pin, "different@example.test")).status_code == 401
    assert customer.post("/admin/login", data=auth(pin, password="wrong")).status_code == 401
    assert customer.get("/admin/").location == "/admin/login"
    assert customer.post("/admin/login", data=auth(pin)).location == "/admin/"
    assert customer.post(f"/admin/users/{uid}/suspension", data={
        "password": ADMIN_PASSWORD, "confirm": "1", "action": "disable", "version": "0"
    }).status_code == 403
    replay = duplicate(customer, site)
    assert customer.post("/logout").status_code == 302
    assert replay.get("/admin/").location == "/admin/login"
    demo = site.test_client()
    assert demo.post("/demo").status_code == 303
    assert demo.get("/admin/").status_code in (403, 404)


def test_login_replay_and_logout(site):
    browser = login_admin(site)
    with site.app_context():
        last = AdminOwner.query.one().last_step
    other = site.test_client()
    same = pyotp.TOTP(ADMIN_SECRET).generate_otp(last)
    assert other.post("/admin/login", data=auth(same)).status_code == 401
    other.set_cookie("joju-owner", browser.get_cookie("joju-owner").value)
    assert other.get("/admin/").location == "/admin/login"
    copy = duplicate(browser, site)
    assert copy.get("/admin/").status_code == 200
    fresh = pyotp.TOTP(ADMIN_SECRET).generate_otp(last + 1)
    assert other.post("/admin/login", data=auth(fresh)).location == "/admin/"
    assert browser.get("/admin/").location == "/admin/login"
    clone = duplicate(other, site)
    assert other.post("/admin/logout").status_code == 303
    assert clone.get("/admin/").location == "/admin/login"
    with site.app_context():
        assert AdminEvent.query.filter_by(action="login_failed").count() == 1


@pytest.mark.parametrize("field,limit", [("last_seen", IDLE), ("session_started", ABSOLUTE)])
def test_deadlines_and_config_fail_closed(site, field, limit):
    admin = login_admin(site)
    site.config["ADMIN_EMAIL"] = ""
    assert admin.get("/admin/").status_code == 404
    site.config["ADMIN_EMAIL"] = "different@example.test"
    assert admin.get("/admin/").status_code == 404
    assert admin.post("/admin/setup").status_code == 404
    site.config["ADMIN_EMAIL"] = EMAIL
    with site.app_context():
        setattr(AdminOwner.query.one(), field, utcnow() - limit - timedelta(seconds=1))
        db.session.commit()
    assert admin.get("/admin/").location == "/admin/login"
    assert admin.post("/admin/users/1/suspension").status_code == 403


def test_recovery_requires_password_and_new_mfa(site):
    client = site.test_client()
    original, _, codes = enroll(client)
    clone = duplicate(client, site)
    other = site.test_client()
    assert other.post("/admin/login", data=auth(codes[0], password="wrong")).status_code == 401
    assert other.post("/admin/login", data=auth(codes[0])).location == "/admin/enroll"
    assert clone.get("/admin/").location == "/admin/login"
    assert other.get("/admin/").location == "/admin/login"
    assert site.test_client().post("/admin/login", data=auth(codes[0])).status_code == 401
    secret = re.search(r'owner-key">([A-Z2-7]+)</code>', other.get("/admin/enroll").text)[1]
    assert secret != original
    result = other.post("/admin/enroll", data=new_password(pyotp.TOTP(secret).now()))
    assert "Save your recovery codes" in result.text and codes[0] not in result.text
    assert site.test_client().post("/admin/login", data=auth(codes[1])).status_code == 401
    assert other.get("/admin/").status_code == 200


def test_password_change_rewraps_totp_and_session_secret_rotation(site):
    browser = login_admin(site)
    previous = duplicate(browser, site)
    with site.app_context():
        last = AdminOwner.query.one().last_step
    fresh = pyotp.TOTP(ADMIN_SECRET).generate_otp(last + 1)
    updated = "a new password from a password manager!"
    changed = browser.post("/admin/security", data={
        "current_password": ADMIN_PASSWORD, **new_password(fresh, updated)})
    assert "Save your recovery codes" in changed.text
    assert previous.get("/admin/").location == "/admin/login"
    site.secret_key = "a different signing key after deployment"
    assert browser.get("/admin/").location == "/admin/login"
    with site.app_context():
        owner = AdminOwner.query.one()
        assert _secret(_cipher(owner, updated), owner.encrypted_totp) == ADMIN_SECRET
        owner.last_step = -1
        db.session.commit()
    assert browser.post("/admin/login", data=auth(pyotp.TOTP(ADMIN_SECRET).now(), password=updated)).status_code == 303


def test_production_host_cookie_headers_and_csrf(site):
    install_admin(site)
    site.config.update(PRODUCTION=True, PUBLIC_URL=ORIGIN, SESSION_COOKIE_SECURE=True,
                       WTF_CSRF_ENABLED=True)
    browser = site.test_client()
    assert browser.get("/admin/login", base_url="https://other.example.test").status_code == 404
    assert browser.get("/admin/login", base_url=ORIGIN.replace("https:", "http:")).status_code == 404
    login = browser.get("/admin/login", base_url=ORIGIN)
    token = re.search('name="csrf_token" value="([^"]+)"', login.text)[1]
    data = auth(pyotp.TOTP(ADMIN_SECRET).now())
    assert browser.post("/admin/login", base_url=ORIGIN, data=data).status_code == 400
    submitted = browser.post("/admin/login", base_url=ORIGIN, headers={"Referer": ORIGIN+"/admin/login"},
                             data={**data, "csrf_token": token})
    cookie = next(c for c in submitted.headers.getlist("Set-Cookie") if c.startswith("__Host-joju-owner="))
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Domain" not in cookie
    dashboard = browser.get("/admin/", base_url=ORIGIN)
    assert dashboard.status_code == 200
    assert "no-store" in dashboard.headers["Cache-Control"]
    assert dashboard.headers["X-Frame-Options"] == "DENY"
    assert "script-src 'none'" in dashboard.headers["Content-Security-Policy"]
    assert "noindex" in dashboard.headers["X-Robots-Tag"]
    assert browser.post("/admin/logout", base_url=ORIGIN, headers={"Referer": ORIGIN+"/admin/"},
                        data={"csrf_token": token}).status_code == 400


def test_mobile_browser_private_setup(site, page, monkeypatch):
    site.config.update(WTF_CSRF_ENABLED=True)
    mailbox = []
    def delivery(address, code, lang, **options):
        assert address == EMAIL and options.get("admin")
        mailbox.append(code)
        return True
    monkeypatch.setattr("app.verification.send_code", delivery)
    server = make_server("127.0.0.1", 0, site, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        page.set_viewport_size({"width": 360, "height": 780})
        page.goto(f"http://127.0.0.1:{server.server_port}/admin")
        page.get_by_label("Email address").fill(EMAIL)
        page.get_by_role("button", name="Send setup code").click()
        page.locator("input[name=code]").fill(mailbox[0])
        page.get_by_role("button", name="Confirm email").click()
        page.locator("details summary").click()
        key = page.locator(".owner-key").inner_text()
        assert page.locator(".owner-qr").evaluate("e => e.naturalWidth > 0")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("input[name=password]").fill(ADMIN_PASSWORD)
        page.locator("input[name=confirm_password]").fill(ADMIN_PASSWORD)
        page.locator("input[name=code]").fill(pyotp.TOTP(key).now())
        page.get_by_role("button", name="Enable MFA and continue").click()
        expect(page.locator(".owner-codes li")).to_have_count(8)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator(".owner-cta").click()
        expect(page.get_by_role("heading", name="Users", exact=True)).to_be_visible()
        page.get_by_role("button", name="Sign out").click()
        expect(page.get_by_role("heading", name="Owner sign-in")).to_be_visible()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
