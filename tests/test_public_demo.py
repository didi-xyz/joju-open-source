"""The public trial is a separate, disposable tenant for each browser session."""
from datetime import timedelta
import re

import pytest
from playwright.sync_api import expect

from app import create_app
from app.demo import DemoSession
from app.extensions import db
from app.integrations import ApiKey
from app.invitations import BookkeeperInvitation
from app.models import Customer, Invoice, Organization, PublicLink, User, utcnow
from app.presence import public_views
from app.services import new_business
from test_rendering import check_qr_geometry, scan_qr


@pytest.fixture
def demo_app():
    app = create_app({
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "TESTING": True, "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False, "DEMO_MODE": False, "SECRET_KEY": "isolated-trial-test",
        "SMTP_HOST": None,
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def start(app, lang="en"):
    browser = app.test_client()
    response = browser.post(f"/demo?lang={lang}")
    assert response.status_code == 303 and response.location == "/dashboard"
    return browser


@pytest.mark.parametrize("language, notice, headings", [
    ("en", "Demo · Do not pay", ("Receipt", "Payment part")),
    ("de", "Demo · Nicht bezahlen", ("Empfangsschein", "Zahlteil")),
    ("fr", "Démo · Ne pas payer", ("Récépissé", "Section paiement")),
    ("it", "Demo · Non pagare", ("Ricevuta", "Sezione pagamento")),
])
def test_demo_qr_bills_in_preview_and_download(demo_app, language, notice, headings):
    client = start(demo_app, language)
    profile = client.get("/api/profile").json
    account = "CH44 3199 9123 0008 8901 2"
    assert profile["iban"] == account and profile["branding"]["swiss_qr"]
    rows = client.get("/api/invoices").json
    assert {row["status"] for row in rows} == {"draft", "issued", "overdue", "paid"}
    for row in rows + client.get("/api/invoices?kind=quote").json:
        doc = client.get(f"/api/invoices/{row['id']}").json
        preview = client.post("/api/preview", json=doc).json
        assert not preview["warning"]
        assert f'<div class="doc-business-name">{doc["business"]["name"]}</div>' in preview["html"]
        if row["kind"] == "quote" or row["status"] == "paid":
            assert "qr-slip" not in preview["html"]
            continue
        assert "qr-slip" in preview["html"] and notice in preview["html"]
        ref = doc["payment_reference"]
        assert ref["type"] == "QRR" and ref["display"] in preview["html"]
        if row["status"] == "issued":
            pdf = client.get(f"/invoices/{row['id']}/pdf").data
            check_qr_geometry(pdf, headings=headings)
            lines = scan_qr(pdf)
            assert lines[3] == account.replace(" ", "")
            assert lines[18:20] == [doc["totals"]["balance"], "CHF"]
            assert lines[20:27] == [""] * 7
            assert lines[27:] == ["QRR", ref["value"], f"{notice} · {doc['number']}", "EPD"]


def test_trial_quote_is_ready_for_billing_and_converts_once(demo_app):
    client = start(demo_app)
    assert b'/quotes?status=accepted' in client.get("/dashboard").data
    rows = client.get("/api/invoices?kind=quote&view=compact").json
    quote, = [doc for doc in rows if doc.get("quote_stage") == "accepted"]
    assert quote["delivery_status"] == "sent"
    path = f"/api/invoices/{quote['id']}"
    result = client.post(path + "/quote-decision", json={"version": quote["version"], "decision": "declined"})
    assert result.json["quote_stage"] == "declined"
    result = client.post(path + "/quote-decision", json={"version": result.json["version"], "decision": "accepted"})
    assert result.json["quote_stage"] == "accepted"
    invoice = client.post(path + "/duplicate", json={"kind": "invoice"}).json
    assert invoice["branding"]["swiss_qr"]
    assert invoice["totals"]["total"] == quote["totals"]["total"]
    assert invoice["id"] == client.post(path + "/duplicate", json={"kind": "invoice"}).json["id"]
    assert b'/quotes?status=accepted' not in client.get("/dashboard").data
    assert client.post("/demo/leave").status_code == 303


def test_new_trial_invoice_shows_qr_when_priced_and_respects_opt_out(demo_app):
    client = start(demo_app)
    draft = client.post("/api/invoices", json={"client_id": "new-demo-invoice"}).json
    empty = client.post("/api/preview", json=draft).json
    assert not empty["warning"] and "qr-slip" not in empty["html"]
    draft["items"] = [{"name": "Design", "quantity": "1", "price": "95"}]
    assert "qr-slip" in client.post("/api/preview", json=draft).json["html"]
    draft["branding"]["swiss_qr"] = False
    assert "qr-slip" not in client.post("/api/preview", json=draft).json["html"]


def test_demos_share_neither_cookies_nor_records(demo_app):
    a, b = start(demo_app, "de"), start(demo_app, "fr")
    assert a.post("/demo").status_code == 302
    with demo_app.app_context():
        actions = public_views()["actions"]
        assert actions["demo"]["today"] == 2
        assert actions["signup"]["today"] == 0
    assert a.get("/api/profile").json["language"] == "de"
    assert b.get("/api/profile").json["language"] == "fr"
    assert a.get("/api/receipts").json["total"] == 1
    assert all(row["inherit_tax"] and row["tax"] == "8.1" for row in a.get("/api/products").json)
    assert b.get("/api/projects").json
    assert a.get("/api/invoices?kind=quote").json
    doc = next(row for row in a.get("/api/invoices").json if row["status"] == "draft")
    assert a.get(f"/invoices/{doc['id']}/pdf").data.startswith(b"%PDF")
    assert b.get(f"/api/invoices/{doc['id']}").status_code == 404
    assert b.get(f"/invoices/{doc['id']}/pdf").status_code == 404
    saved = a.post("/api/customers", json={"name": "Isolated demo edit"})
    assert saved.status_code == 201
    assert a.get("/api/customers?q=Isolated").json == [saved.json]
    assert b.get("/api/customers?q=Isolated").json == []
    assert b.get(f"/api/customers/{saved.json['id']}").status_code == 404
    with a.session_transaction() as state:
        assert not state.permanent
        first = state["organization_id"]
    with b.session_transaction() as state:
        assert first != state["organization_id"]
    assert b.get(f"/api/profile?workspace={first}").status_code == 409
    assert a.post("/demo").location == "/"
    assert a.post("/demo/leave?lang=de", data={"register": "1"}).location == "/register?lang=de"
    assert a.get("/api/profile").status_code == 401
    assert b.get("/api/profile").status_code == 200
    with demo_app.app_context():
        assert DemoSession.query.count() == 1 and db.session.get(Organization, first) is None
        assert not Customer.query.filter_by(organization_id=first).count()
    assert b.post("/logout").status_code == 303
    with demo_app.app_context():
        assert not any(model.query.count() for model in (User, Organization, DemoSession, Invoice))


def test_trial_has_no_external_or_privileged_actions(demo_app, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A demo attempted external delivery or extraction")
    for method in ("smtplib.SMTP", "smtplib.SMTP_SSL", "app.invitations._deliver", "app.receipts.extract"):
        monkeypatch.setattr(method, forbidden)
    client = start(demo_app)
    issued = next(r for r in client.get("/api/invoices").json if r["status"] != "draft")
    doc = f"/api/invoices/{issued['id']}"
    for path in ("/settings/access", "/settings/api", "/api/settings/keys", "/workspaces"):
        assert client.get(path).status_code == 403
    for path in ("/settings/access", "/api/settings/keys", "/invite/accept", "/workspaces/1/switch",
                 "/api/receipts", "/api/receipts/1/find-date", "/api/logo", "/verify-email/resend",
                 f"{doc}/send", f"{doc}/mark-sent", f"{doc}/share", f"{doc}/attachments"):
        assert client.post(path, json={"email": "recipient@example.test"}).status_code == 403
    local = client.post(f"{doc}/email-draft", json={"email": "recipient@example.test"})
    assert local.status_code == 200 and local.mimetype == "message/rfc822"
    assert b"X-Unsent: 1" in local.data and b"application/pdf" in local.data
    assert client.put("/api/receipts/preferences", json={"ai": True}).status_code == 403
    assert client.post("/api/customers", json={"name": "A" * 70000}).status_code == 413
    assert client.get("/api-docs", follow_redirects=True).status_code == 200
    with demo_app.app_context():
        assert not any(model.query.count() for model in (ApiKey, BookkeeperInvitation, PublicLink))
        user = User.query.one()
        assert not user.email_verified_at and not user.password_hash


def test_expired_malformed_and_replayed_sessions_fail_closed(demo_app):
    with demo_app.app_context():
        user, oid = new_business("Owner", "Real company", "real@example.test", "example-test-only")
        db.session.commit()
        uid = user.id
    browser = start(demo_app)
    old_cookie = browser.get_cookie("session").value
    for token in (None, "bad", "x" * 43, 10):
        copy = demo_app.test_client()
        copy.set_cookie("session", old_cookie)
        with copy.session_transaction() as state:
            state["demo_token"] = token
        assert copy.get("/api/profile").status_code == 401
    with demo_app.app_context():
        DemoSession.query.one().expires_at = utcnow() - timedelta(seconds=1)
        db.session.commit()
    assert browser.get("/api/profile").status_code == 401
    other = start(demo_app)
    browser.set_cookie("session", old_cookie)
    assert browser.get("/api/profile").status_code == 401
    assert other.get("/api/profile").status_code == 200
    with demo_app.app_context():
        assert DemoSession.query.count() == 1
        assert db.session.get(Organization, oid).name == "Real company"
        assert db.session.get(User, uid).email == "real@example.test"


def test_demo_purge_only_removes_expired_workspaces(demo_app):
    expired, live = start(demo_app), start(demo_app)
    with expired.session_transaction() as state:
        old_id = state["organization_id"]
    with demo_app.app_context():
        db.session.get(DemoSession, old_id).expires_at = utcnow() - timedelta(minutes=1)
        db.session.commit()
    result = demo_app.test_cli_runner().invoke(args=["demo", "purge"])
    assert result.exit_code == 0 and "Removed 1" in result.output
    assert expired.get("/api/profile").status_code == 401
    assert live.get("/api/profile").status_code == 200


def test_https_trial_requires_csrf_and_expires_on_browser_close(monkeypatch):
    origin = "https://joju.example"
    monkeypatch.setenv("APP_ENV", "production")
    app = create_app({
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "TESTING": True, "PUBLIC_URL": origin,
        "RATELIMIT_STORAGE_URI": "memory://", "SECRET_KEY": "x" * 32, "SMTP_HOST": None,
    })
    with app.app_context():
        db.create_all()
    browser = app.test_client()
    html = browser.get("/", base_url=origin, follow_redirects=True, headers={"Accept-Language": "en-GB"}).text
    assert "Try the demo" in html
    token = re.search('name="csrf_token" value="([^"]+)"', html).group(1)
    assert browser.post("/demo", base_url=origin).status_code == 400
    response = browser.post("/demo", base_url=origin, data={"csrf_token": token},
                            headers={"Referer": origin + "/"})
    assert response.status_code == 303
    header = response.headers["Set-Cookie"]
    assert "Secure" in header and "HttpOnly" in header and "Expires" not in header
    dashboard = browser.get("/dashboard", base_url=origin).text
    assert "Private demo" in dashboard and "/settings/access" not in dashboard
    token = re.search('name="csrf_token" value="([^"]+)"', dashboard).group(1)
    add = browser.post("/api/customers", base_url=origin, json={"name": "New trial contact"},
                       headers={"Referer": origin + "/dashboard", "X-CSRFToken": token})
    assert add.status_code == 201
    with app.app_context():
        db.engine.dispose()


def test_mobile_trial_preserves_isolation_and_exits_to_registration(page, live_url):
    page.set_viewport_size({"width": 360, "height": 760})
    page.goto(live_url + "/?lang=de")
    page.get_by_role("button", name="Demo ausprobieren").click()
    expect(page.locator(".demo-strip")).to_be_visible()
    expect(page.locator(".mg-recent")).to_contain_text("Alpine Labs")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    examples = page.locator(".mg-recent").get_by_role("link", name=re.compile("QR-Rechnung ansehen"))
    expect(examples).to_have_count(2)
    examples.first.click()
    expect(page.locator(".qr-slip")).to_contain_text("Demo · Nicht bezahlen")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(live_url + "/invoices/new")
    page.locator(".add-item").click()
    expect(page.locator(".line-name").first).to_be_visible()
    with page.expect_response(lambda r: r.request.method == "PUT" and "/api/invoices/" in r.url) as saved:
        page.locator(".line-name").first.fill("Demo work")
    assert saved.value.ok
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    page.reload()
    expect(page.locator(".line-name").first).to_have_value("Demo work")
    page.goto(live_url + "/receipts")
    expect(page.locator(".rc-card")).to_contain_text("Papeterie Alpina")
    expect(page.locator("input[type=file]")).to_have_count(0)
    page.get_by_role("button", name="Konto erstellen").click()
    page.wait_for_url("**/register?lang=de")
    expect(page.locator(".demo-strip")).to_have_count(0)
