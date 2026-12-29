"""Bookkeeper, staff and administrator access, delivery and session switching."""

from joju_mailbox import verified_post, confirm_in_browser
from datetime import date, timedelta
from urllib.parse import urlsplit

from playwright.sync_api import expect
import pytest

from app import create_app
from app.extensions import db
from app.invitations import BookkeeperInvitation
from app.models import AuditEvent, Invoice, Membership, User, utcnow


@pytest.fixture
def account_app():
    app = create_app({
        "TESTING": True, "DEMO_MODE": True, "SECRET_KEY": "test-bookkeeper",
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False, "SMTP_HOST": None, "PUBLIC_URL": "",
    })
    with app.app_context():
        db.create_all()
        result = app.test_cli_runner().invoke(args=["seed-demo"])
        assert result.exit_code == 0, result.exception
        Invoice.query.filter_by(number="INV-1041").one().issue_date = date(2018, 8, 31)
        db.session.commit()
    yield app
    with app.app_context():
        db.engine.dispose()


def owner(app):
    c = app.test_client()
    assert c.post("/login", data={"demo": "1"}).status_code == 302
    return c


def new_owner(app, address):
    c = app.test_client()
    assert verified_post(c, "/register", data={"email": address, "company": "Acme", "name": "Ana",
                                    "password": "first-password"}).status_code == 302
    return c


def invite(c, address="accountant@example.test", **grant):
    result = c.post("/settings/access", json={"email": address, **grant})
    assert result.status_code == 201 and result.json["delivery"] == "disabled"
    token = urlsplit(result.json["link"]).fragment
    assert token and token not in urlsplit(result.json["link"]).path
    return token, result.json["members"][0]["id"]


def accept(c, token):
    result = verified_post(c, "/invite/accept", json={
        "token": token, "name": "Test", "password": "second-password",
        "role": "owner", "permissions": ["settings"], "organization_id": 999, "email": "other@example.test",
    })
    if result.status_code == 302:
        return result.location
    assert result.status_code == 200, result.get_data(as_text=True)
    return result.json["url"]


def test_staff_access_is_explicit_and_applies_to_live_sessions(account_app):
    actor = owner(account_app)
    for role, permissions in [
        ("admin", []), (["editor"], []), ("editor", None), ("editor", []),
        ("editor", "invoices"), ("editor", [["receipts"]]), ("editor", ["settings"]),
        ("editor", ["receipts", "receipts"]), ("owner", ["invoices"]), ("viewer", ["customers"]),
    ]:
        result = actor.post("/settings/access", json={
            "email": "teammate@example.test", "role": role, "permissions": permissions,
        })
        assert result.status_code == 422
    old, key = invite(actor, "teammate@example.test")
    update = f"/settings/access/{key}/update"
    other_company = new_owner(account_app, "unrelated@example.test")
    assert other_company.post(update, json={"role": "owner"}).status_code == 410
    assert actor.post(update, json={"role": "editor", "permissions": []}).status_code == 422
    replaced = actor.post(update, json={"role": "editor", "permissions": ["customers", "receipts"]})
    assert replaced.status_code == 200
    fresh = urlsplit(replaced.json["link"]).fragment
    assert fresh and fresh != old
    staff = account_app.test_client()
    assert staff.post("/invite/accept", json={"token": old}).status_code == 410
    for code, label in (("en", "Receipts"), ("fr", "Justificatifs"), ("de", "Belege"), ("it", "Giustificativi")):
        details = staff.post("/invite/check", json={"token": fresh}, headers={"X-UI-Language": code})
        assert label in details.json["access"]
    assert accept(staff, fresh) == "/receipts"
    assert staff.get("/receipts").status_code == 200
    assert staff.get("/api/customers").status_code == 200
    for path in ("/settings", "/settings/api", "/api/settings/keys", "/settings/access",
                 "/api/invoices", "/payments", "/statistics", "/projects"):
        assert staff.get(path).status_code == 403
    assert staff.post(update, json={"role": "owner"}).status_code == 403
    assert staff.post("/settings/access", json={"email": "anyone@example.test"}).status_code == 403
    assert actor.post(update, json={"role": "editor", "permissions": ["projects"]}).status_code == 200
    assert staff.get("/api/customers").status_code == 403
    assert staff.get("/receipts").status_code == 403
    assert staff.get("/").location == "/projects"
    assert actor.post(update, json={"role": "viewer"}).status_code == 200
    assert staff.get("/statistics").status_code == 200
    assert staff.post("/api/receipts", json={}).status_code == 403
    assert actor.post(f"/settings/access/{key}/revoke").status_code == 200
    assert staff.get("/api/receipts").status_code == 401


def test_admin_demotion_and_revocation_retire_credentials_per_company(account_app):
    from app.integrations import ApiKey

    founder = owner(account_app)
    admin = new_owner(account_app, "admin@example.test")
    def create_key(c):
        result = c.post("/api/settings/keys", json={"name": "Sample integration"})
        assert result.status_code == 201
        return result.json["key"]["id"]

    separate_key = create_key(admin)
    founder_key = create_key(founder)
    token, key = invite(founder, "admin@example.test", role="owner")
    assert accept(admin, token) == "/dashboard"
    update = f"/settings/access/{key}/update"
    revoke = f"/settings/access/{key}/revoke"
    assert admin.get("/settings/access").status_code == 200
    assert admin.post(update, json={"role": "viewer"}).status_code == 410
    assert admin.post(revoke).status_code == 410
    assert admin.post("/settings/access", json={"email": "demo@joju.test"}).status_code == 409
    company_key = create_key(admin)
    pending_token, _ = invite(admin, "next@example.test", role="editor", permissions=["projects"])
    assert founder.post(update, json={"role": "editor", "permissions": ["customers"]}).status_code == 200
    assert admin.get("/settings/access").status_code == 403
    assert admin.get("/api/settings/keys").status_code == 403
    assert founder.post(update, json={"role": "owner"}).status_code == 200
    assert account_app.test_client().post("/invite/check", json={"token": pending_token}).status_code == 410
    second_key = create_key(admin)
    with account_app.app_context():
        assert db.session.get(ApiKey, company_key).revoked_at
    assert founder.post(revoke).status_code == 200
    assert admin.get("/api/settings/keys").status_code == 401
    with account_app.app_context():
        assert db.session.get(ApiKey, second_key).revoked_at
        assert db.session.get(ApiKey, separate_key).revoked_at is None
        assert db.session.get(ApiKey, founder_key).revoked_at is None
        assert db.session.get(Membership, (1, 1)).role == "owner"
    assert founder.get("/settings/access").status_code == 200


def test_new_bookkeeper_can_export_prior_years_but_never_edit(account_app):
    c = owner(account_app)
    token, key = invite(c)
    guest = account_app.test_client()
    assert guest.post("/invite/check", json={"token": token}).json["mode"] == "register"
    accept(guest, token)
    assert guest.post("/invite/accept", json={"token": token}).status_code == 410
    with account_app.app_context():
        user = User.query.filter_by(email="accountant@example.test").one()
        assert Membership.query.filter_by(user_id=user.id).one().role == "viewer"
        assert token not in BookkeeperInvitation.query.one().token_hash
        assert all(token not in repr(event.details) for event in AuditEvent.query)
    with guest.session_transaction() as session:
        assert token not in str(session)
    assert guest.get("/statistics").status_code == 200
    assert guest.get("/receipts").status_code == 200
    assert guest.get("/api/receipts").status_code == 200
    result = guest.get("/statistics/export.csv?start=2018-01-01&end=2018-12-31")
    assert result.status_code == 200 and b"INV-1041" in result.data
    assert guest.get("/api/profile").json["role"] == "viewer"
    for path in ("/invoices/new", "/settings/access", "/invoices/8/edit"):
        assert guest.get(path).status_code == 403
    for path in ("/api/customers", "/api/invoices", "/api/receipts", "/api/invoices/8/issue", "/settings/access",
                 f"/settings/access/{key}/revoke"):
        assert guest.post(path, json={}).status_code == 403
    assert guest.put("/api/profile", json={}).status_code == 403
    assert c.post(f"/settings/access/{key}/revoke").status_code == 200
    assert guest.get("/api/invoices").status_code == 401
    assert guest.get("/statistics").status_code == 302


def test_invite_is_bound_to_authenticated_account(account_app):
    c = owner(account_app)
    recipient = new_owner(account_app, "recipient@example.test")
    other = new_owner(account_app, "another@example.test")
    token, key = invite(c, "recipient@example.test")
    assert other.post("/invite/check", json={"token": token}).json == {"mode": "different"}
    assert other.post("/invite/accept", json={"token": token}).status_code == 403
    assert other.post(f"/settings/access/{key}/revoke").status_code == 410
    assert other.post("/workspaces/1/switch").status_code == 404
    guest = account_app.test_client()
    assert guest.post("/invite/check", json={"token": token}).json["mode"] == "login"
    assert guest.post("/invite/accept", json={
        "token": token, "name": "Imposter", "password": "incorrect-pass",
    }).status_code == 401
    assert recipient.post("/invite/check", json={"token": token}).json["mode"] == "confirm"
    accept(recipient, token)
    assert recipient.get("/api/profile").json["role"] == "viewer"
    assert recipient.post("/workspaces/2/switch").status_code == 302
    # Old tabs must never silently export the newly selected company's records.
    for path in ("/customers/export.xlsx?", "/receipts/export.zip?",
                 "/statistics/export.csv?start=2018-01-01&end=2018-12-31&"):
        assert recipient.get(path + "workspace=1").status_code == 409
    assert recipient.get("/api/receipts", headers={"X-Joju-Workspace": "1"}).status_code == 409
    assert recipient.get("/customers/export.xlsx?workspace=2").status_code == 200
    assert recipient.get("/api/profile").json["role"] == "owner"
    assert recipient.get("/api/invoices").json == []
    assert recipient.post("/workspaces/1/switch").status_code == 302
    assert recipient.get("/api/profile").json["role"] == "viewer"
    assert c.post("/settings/access", json={"email": "recipient@example.test"}).status_code == 409
    assert c.post(f"/settings/access/{key}/revoke").status_code == 200
    new_token, _ = invite(c, "recipient@example.test")
    assert guest.post("/invite/accept", json={
        "token": new_token, "password": "first-password",
    }).status_code == 200
    assert recipient.get("/api/profile").status_code == 401  # old grant cannot reactivate
    assert guest.get("/api/profile").json["role"] == "viewer"


def test_replaced_expired_and_revoked_links_are_invalid(account_app):
    c = owner(account_app)
    guest = account_app.test_client()
    assert c.post("/settings/access", json={"email": "bad"}).status_code == 422
    original, _ = invite(c)
    replacement, key = invite(c)
    assert guest.post("/invite/check", json={"token": original}).status_code == 410
    assert c.post(f"/settings/access/{key}/revoke").status_code == 200
    assert guest.post("/invite/check", json={"token": replacement}).status_code == 410
    expired, key = invite(c)
    with account_app.app_context():
        db.session.get(BookkeeperInvitation, key).expires_at = utcnow() - timedelta(seconds=1)
        db.session.commit()
    assert guest.post("/invite/accept", json={"token": expired}).status_code == 410
    assert guest.post("/invite/check", json={"token": ["invalid"]}).status_code == 410


def test_smtp_send_and_failure_fallback(account_app, monkeypatch):
    from unittest.mock import MagicMock

    smtp = MagicMock()
    monkeypatch.setattr("app.invitations.smtplib.SMTP", smtp)
    account_app.config.update(SERVER_NAME="billing.example.test", SMTP_HOST="smtp.example.test",
                              SMTP_FROM="accounts@example.test", SMTP_SSL=False,
                              SMTP_STARTTLS=True, PUBLIC_URL="https://billing.example.test")
    c = owner(account_app)
    result = c.post("/settings/access", json={"email": "a@example.test"})
    assert result.status_code == 201 and result.json["delivery"] == "sent" and not result.json["link"]
    connection = smtp.return_value.__enter__.return_value
    connection.starttls.assert_called_once()
    message = connection.send_message.call_args.args[0]
    assert message["To"] == "a@example.test"
    link = next(line for line in message.get_content().splitlines() if "https://" in line)
    assert link.startswith("https://billing.example.test/invite?lang=en#")
    connection.send_message.side_effect = OSError("offline")
    failure = c.post("/settings/access", json={"email": "b@example.test"})
    assert failure.json["delivery"] == "failed"
    assert failure.json["link"].startswith("https://billing.example.test/invite?lang=en#")
    account_app.config.update(PUBLIC_URL="", SMTP_HOST="localhost")
    fallback = c.post("/settings/access", json={"email": "c@example.test"})
    assert fallback.json["delivery"] == "local"
    assert fallback.json["link"].startswith("/invite?lang=en#")
    assert connection.send_message.call_count == 2


def test_mobile_invitation_and_workspace_csrf_rotation(page, live_url, browser):
    page.set_default_timeout(7000)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/settings/access")
    page.get_by_label("Email address").fill("alex@example.test")
    page.get_by_role("button", name="Send invitation").click()
    field = page.get_by_label("Invitation link")
    expect(field).to_be_visible()
    url = field.input_value()
    assert urlsplit(url).fragment
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    reader = browser.new_page(viewport={"width": 390, "height": 844})
    reader.set_default_timeout(7000)
    reader.goto(url)
    reader.get_by_label("Your name").fill("Alex")
    assert "#" not in reader.url
    reader.locator("input[type=password]").fill("bookkeeping-123")
    reader.locator("[name=accept_terms]").check()
    reader.get_by_role("button", name="Create account and accept").click()
    confirm_in_browser(reader)
    reader.wait_for_url("**/statistics")
    expect(reader.get_by_role("button", name="Export", exact=True)).to_be_visible()
    expect(reader.locator(".quick-create")).to_have_count(0)
    reader.goto(live_url + "/workspaces")
    expect(reader.locator(".invites-person")).to_contain_text("Bookkeeper")
    old_token = reader.locator("meta[name=csrf-token]").get_attribute("content")
    headers = {"X-CSRFToken": old_token}
    switch = reader.request.post(live_url + "/workspaces/1/switch", headers=headers, max_redirects=0)
    assert switch.status == 302
    assert reader.request.post(live_url + "/api/products", headers=headers, data={}).status == 400
    page.reload()
    page.on("dialog", lambda prompt: prompt.accept())
    page.get_by_role("button", name="Revoke access").click()
    expect(page.locator("#notifications")).to_contain_text("Access revoked")
    assert reader.request.get(live_url + "/api/invoices").status == 401
    reader.close()


def test_mobile_staff_role_picker_and_live_edit(page, live_url, browser):
    page.set_default_timeout(7000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/settings/access")
    form = page.locator(".invites-form")
    expect(form.get_by_role("combobox")).to_have_value("viewer")
    form.get_by_label("Email address").fill("employee@example.test")
    form.get_by_role("combobox").select_option("editor")
    submit = form.get_by_role("button", name="Send invitation")
    expect(submit).to_be_disabled()
    form.get_by_role("checkbox", name="Customers").check()
    submit.click()
    field = page.get_by_label("Invitation link")
    expect(field).to_be_visible()
    expect(form.get_by_role("combobox")).to_have_value("viewer")
    staff = browser.new_page()
    staff.set_default_timeout(7000)
    staff.goto(field.input_value())
    staff.get_by_label("Your name").fill("Sam")
    expect(staff.locator(".auth-body")).to_contain_text("Customers")
    staff.locator("input[type=password]").fill("test-staff-password")
    staff.locator("[name=accept_terms]").check()
    staff.get_by_role("button", name="Create account and accept").click()
    confirm_in_browser(staff)
    staff.wait_for_url("**/customers")
    assert staff.request.get(live_url + "/api/receipts").status == 403
    page.reload()
    page.get_by_role("button", name="Edit access").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("checkbox", name="Customers")).to_be_checked()
    dialog.get_by_role("checkbox", name="Customers").uncheck()
    dialog.get_by_role("checkbox", name="Receipts").check()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="Save access").click()
    expect(page.locator("#notifications")).to_contain_text("Access updated")
    assert staff.request.get(live_url + "/api/receipts").status == 200
    assert staff.request.get(live_url + "/api/customers").status == 403
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    staff.close()
    assert not errors
