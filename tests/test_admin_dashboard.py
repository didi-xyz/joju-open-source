"""The platform owner sees account metadata, not customer documents or credentials."""
from datetime import date, datetime, timedelta, timezone
import re
from threading import Thread

import pyotp
import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from admin_fixtures import ADMIN_PASSWORD, ADMIN_SECRET, install_admin, login_admin
from app import create_app
from app.admin_dashboard import PAGE_SIZE
from app.demo import DemoSession
from app.extensions import db
from app.integrations import ApiKey
from app.models import (
    AdminEvent, AuditEvent, Invoice, Membership, Organization, Receipt, User, utcnow,
)


@pytest.fixture
def directory():
    app = create_app({
        "TESTING": True, "ADMIN_EMAIL": "owner@example.test", "SECRET_KEY": "test" * 16,
        "SESSION_COOKIE_SECURE": False, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False, "SMTP_HOST": None,
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def _person(address, *, name="Avery Example", disabled=False, verified=True):
    user = User(name=name, email=address, password_hash="hidden-credential",
                email_verified_at=utcnow() if verified else None,
                disabled_at=utcnow() if disabled else None)
    db.session.add(user)
    db.session.flush()
    return user


def _company(user, name, role):
    organization = Organization(name=name)
    db.session.add(organization)
    db.session.flush()
    db.session.add(Membership(user_id=user.id, organization_id=organization.id, role=role,
                              permissions=["invoices", "receipts"] if role == "editor" else None))
    return organization.id


def test_owner_directory_filters_paginates_and_excludes_demo_users(directory):
    with directory.app_context():
        for index in range(PAGE_SIZE + 2):
            _person(f"team{index:02d}@example.test", name=f"Staff {index:02d}")
        _person("disabled@example.test", name="Person <A>", verified=False, disabled=True)
        _person("100%match@example.test", verified=False)
        guest = _person("sample@demo.joju.invalid")
        demo = _person("demo@joju.test")
        marked = _person("another-sample@example.test")
        guest_ids = [guest.id, demo.id, marked.id]
        db.session.add(DemoSession(user_id=marked.id, organization_id=_company(marked, "Demo", "owner"),
                                   token_hash="x" * 64, expires_at=utcnow() + timedelta(minutes=10)))
        db.session.commit()
    assert directory.test_client().get("/admin/").status_code != 200
    admin = login_admin(directory)
    result = admin.get("/admin/")
    assert result.status_code == 200
    assert 'method="post"' in result.text and 'name="q"' in result.text
    assert "demo.joju.invalid" not in result.text and "another-sample" not in result.text
    assert "demo@joju.test" not in result.text
    for uid in guest_ids:
        assert admin.get(f"/admin/users/{uid}").status_code == 404
    first = admin.post("/admin/", data={"q": "sTaFf", "status": "verified"})
    second = admin.post("/admin/", data={"q": "sTaFf", "status": "verified", "page": "2"})
    assert "Page 1 of 2" in first.text and "Page 2 of 2" in second.text
    assert "team00@example.test" not in first.text and "team00@example.test" in second.text
    assert not any("sTaFf" in link for link in re.findall(r'(?:href|action)="([^"]+)"', first.text))
    disabled = admin.post("/admin/", data={"status": "disabled"})
    assert "Person &lt;A&gt;" in disabled.text and "team00" not in disabled.text
    pending = admin.post("/admin/", data={"status": "unverified"})
    assert "disabled@example.test" in pending.text and "100%match@example.test" in pending.text
    literal = admin.post("/admin/", data={"q": "%"})
    assert "100%match@example.test" in literal.text and "disabled@example.test" not in literal.text
    assert "No matching users" in admin.post("/admin/", data={"q": "nobody"}).text
    assert admin.post("/admin/", data={"status": "unknown"}).status_code == 400


def test_adoption_counts_once_per_workspace_and_excludes_tests_and_demos(directory):
    with directory.app_context():
        now = utcnow()
        for i, address in enumerate(("studio@company.example.org", "team@company.example.org",
                                     "past@company.example.org", "user@demo.joju.invalid",
                                     "trial@company.example.org", "user@example.org", "user@local.test",
                                     "blocked@company.example.org", "pending@company.example.org")):
            user = _person(address, disabled=i == 7, verified=i != 8)
            oid = _company(user, "private-workspace", "owner")
            if i == 4:
                db.session.add(DemoSession(user_id=user.id, organization_id=oid, token_hash="z" * 64,
                                           expires_at=now + timedelta(minutes=1)))
            when = now - timedelta(days=31 if i == 2 else 1)
            for j in range(2):
                db.session.add(ApiKey(name="private-connection", organization_id=oid, created_by=user.id,
                                      prefix="private-prefix", token_hash=f"{i}{j}" * 32, last_used_at=when,
                                      scope="invoices" if i == 1 else "assistant"))
                db.session.add(AuditEvent(organization_id=oid, actor_id=user.id, created_at=when,
                                          action="automation_snooze" if i == 1 else "automation_reminder",
                                          details={"message": "private-payload"}))
        db.session.commit()
    form = {"workspace_activity": "show"}
    assert directory.test_client().post("/admin/", data=form).status_code != 200
    owner = login_admin(directory)
    assert "Used the API" not in owner.get("/admin/").text
    result = owner.post("/admin/", data=form)
    assert result.status_code == 200 and "no-store" in result.headers["Cache-Control"]
    activity = result.text.split('id="workspace-activity">', 1)[1].split("</section>", 1)[0]
    assert "<dt>Eligible workspaces today</dt><dd>3</dd>" in activity
    assert "<dt>Used the API</dt><dd>2</dd>" in activity
    assert "<dt>Used an assistant key</dt><dd>1</dd>" in activity
    assert "<dt>Used automations</dt><dd>1</dd>" in activity
    assert "private-" not in result.text and "@company" not in activity
    directory.config["WTF_CSRF_ENABLED"] = True
    assert owner.post("/admin/", data=form).status_code == 400


def _document(oid, number, kind="invoice"):
    doc = Invoice(organization_id=oid, number=number, kind=kind, business={}, branding={}, options={},
                  customer={"name": "private-customer"}, issue_date=date.today(), due_date=date.today(),
                  currency="CHF", paid=0, discount=0, shipping=0, total=0)
    db.session.add(doc)
    db.session.flush()
    return doc.id


def test_user_activity_separates_workspace_totals_and_never_renders_payloads(directory):
    with directory.app_context():
        target = _person("target@example.test", name="Teacher Two")
        other = _person("other@example.test")
        uid = target.id
        oid = _company(target, "Blue Studio", "editor")
        _company(target, "Green Studio", "viewer")
        db.session.add(Membership(user_id=other.id, organization_id=oid, role="owner"))
        invoice = _document(oid, "private-invoice")
        quote = _document(oid, "private-quote", "quote")
        api_doc = _document(oid, "private-integration")
        teammate = _document(oid, "private-other")
        for user_id, action, doc_id in (
            (uid, "created", invoice), (uid, "issued", invoice), (uid, "sent", invoice),
            (uid, "duplicated", quote), (uid, "receipt_uploaded", None),
            (None, "created", api_doc), (other.id, "created", teammate),
            (other.id, "sent", teammate), (other.id, "receipt_uploaded", None),
            (uid, "workspace_switched", None),
        ):
            db.session.add(AuditEvent(actor_id=user_id, organization_id=oid, invoice_id=doc_id,
                                      action=action, details={"detail": "private-event-detail"}))
        db.session.add(AuditEvent(actor_id=uid, organization_id=oid, action="registered", details={},
                                  created_at=datetime(2025, 7, 1, 16, 12, tzinfo=timezone.utc)))
        db.session.add(Receipt(organization_id=oid, uploaded_by=other.id, filename="private-file",
                               merchant="private-merchant", content=b"private-contents", digest="x" * 64,
                               mime="image/png", pages=1, source="manual"))
        db.session.add(AdminEvent(action="enabled", user_id=uid, details={"private-count": 1}))
        db.session.commit()
    path = f"/admin/users/{uid}"
    assert directory.test_client().get(path).status_code != 200
    admin = login_admin(directory)
    dashboard = admin.get("/admin/").text
    assert "Account enabled" in dashboard and "Teacher Two" in dashboard
    body = admin.get(path).text
    for label in ("Invoices created", "Quotes created", "Receipt uploads", "Marked as sent"):
        assert f"<dt>{label}</dt><dd>1</dd>" in body
    assert "<dt>Invoices</dt><dd>3</dd>" in body
    assert "Staff" in body and "Receipts, Invoices" in body and "Bookkeeper" in body
    assert "Blue Studio" in body and "Green Studio" in body
    assert "01 Jul 2025, 18:12" in body and "01 Jul 2025, 18:12" in dashboard
    for sensitive in ("private-", "hidden-credential", "other@example.test", "/api/invoices/"):
        assert sensitive not in body
    assert "private-count" not in dashboard
    assert admin.get("/admin/users/999999").status_code == 404


def test_detail_requires_confirmation_and_disallows_owner_action(directory):
    with directory.app_context():
        person = _person("example@example.test")
        _company(person, "Test Workspace", "owner")
        uid, version = person.id, person.auth_version
        protected = _person("owner@example.test").id
        db.session.commit()
    admin = login_admin(directory)
    assert 'name="confirm"' not in admin.get(f"/admin/users/{protected}").text
    path = f"/admin/users/{uid}"
    page = admin.get(path).text
    assert 'name="action" value="disable"' in page
    assert 'name="confirm" value="1" required' in page
    assert 'name="password" type="password"' in page
    assert 'name="version" value="' + str(version) + '"' in page
    action = re.search(r'<form method="post" action="([^"]+)">\s*<input[^>]+>\s*'
                       r'<input type="hidden" name="action"', page).group(1)
    form = {"action": "disable", "version": version, "password": ADMIN_PASSWORD}
    admin.post(action, data=form)
    with directory.app_context():
        assert db.session.get(User, uid).disabled_at is None
    admin.post(action, data={**form, "confirm": "1"})
    disabled = admin.get(path).text
    assert 'name="action" value="enable"' in disabled
    assert "Account disabled" in disabled
    with directory.app_context():
        newer = db.session.get(User, uid).auth_version
        assert newer > version
    admin.post(action, data={**form, "action": "enable", "version": newer, "confirm": "1"})
    restored = admin.get(path).text
    assert 'name="action" value="disable"' in restored and "Account enabled" in restored


def test_owner_directory_mobile_search_and_access_confirmation(directory, page):
    directory.config.update(WTF_CSRF_ENABLED=True)
    install_admin(directory)
    with directory.app_context():
        account = _person("sales-team-coordinator-test@sample-workspace.example.test",
                          name="Charlie Longname Example")
        _company(account, "Sample Workspace", "editor")
        _person("other@example.test", disabled=True)
        db.session.commit()
    server = make_server("127.0.0.1", 0, directory, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f"http://127.0.0.1:{server.server_port}"
        page.set_viewport_size({"width": 360, "height": 720})
        page.goto(origin + "/admin/login")
        page.locator("input[name=email]").fill(directory.config["ADMIN_EMAIL"])
        page.locator("input[name=password]").fill(ADMIN_PASSWORD)
        page.locator("input[name=code]").fill(pyotp.TOTP(ADMIN_SECRET).now())
        page.get_by_role("button", name="Sign in").click()
        expect(page.locator(".adm-person")).to_have_count(2)
        visitor = page.context.new_page()
        try:
            with visitor.expect_response(origin + "/presence", timeout=7000) as signal:
                visitor.goto(origin + "/?lang=en", referer="https://chatgpt.com/")
            assert signal.value.status == 204
            request = signal.value.request
            assert {"cookie", "referer"}.isdisjoint(request.all_headers())
            assert request.all_headers().get("x-joju-opened") == "1"
            assert request.all_headers().get("x-joju-source") == "ai"
            assert "chatgpt.com" not in str(request.all_headers()) + request.post_data
            assert request.post_data_json["area"] == "home"
            assert set(request.post_data_json) == {"area", "page", "visible"}
            for event, visible in (("pagehide", False), ("pageshow", True)):
                with visitor.expect_response(origin + "/presence", timeout=7000) as change:
                    visitor.evaluate("name => dispatchEvent(new Event(name))", event)
                assert change.value.request.post_data_json["visible"] is visible
                assert "x-joju-opened" not in change.value.request.all_headers()
                assert "x-joju-source" not in change.value.request.all_headers()
            page.get_by_role("link", name="Live visitors").click()
            expect(page.locator(".adm-stats dd").first).to_have_text("1")
            expect(page.locator("dt", has_text="AI assistants").locator("..").locator("dd")).to_have_text("1")
            expect(page.locator(".adm-live-total")).to_have_text("1 active page")
            expect(page.locator(".adm-live")).to_contain_text("Homepage")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(page.get_by_role("table", name="Free invoice maker")).to_contain_text("PDFs generated")
            expect(page.get_by_role("table", name="Daily usage").locator("tbody tr")).to_have_count(7)
            for width in (320, 1280, 360):
                page.set_viewport_size({"width": width, "height": 720})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.locator(".adm-usage table").evaluate_all(
                    "tables => tables.every(t => t.scrollWidth <= t.clientWidth + 1)")
        finally:
            visitor.close()
        page.goto(origin + "/admin/")
        page.get_by_role("searchbox").fill("coordinator")
        page.get_by_role("button", name="Search").click()
        expect(page.locator(".adm-person")).to_have_count(1)
        assert page.url == origin + "/admin/"
        page.get_by_role("button", name="Show activity").click()
        expect(page.locator("#workspace-activity")).to_contain_text("Used the API")
        expect(page.locator(".adm-person")).to_have_count(1)
        assert page.url == origin + "/admin/#workspace-activity"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator(".adm-person").click()
        expect(page.locator(".adm-workspaces")).to_contain_text("Sample Workspace")
        page.locator(".adm-action summary").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("input[name=confirm]").check()
        page.locator("input[name=password]").fill(ADMIN_PASSWORD)
        page.get_by_role("button", name="Disable account", exact=True).last.click()
        expect(page.locator(".adm-action summary")).to_have_text("Enable account")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
