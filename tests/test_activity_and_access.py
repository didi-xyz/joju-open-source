"""Owner-only presence totals, opt-in payroll rights and disposable sample companies."""
from datetime import datetime, timedelta
from io import BytesIO
import re
from unittest.mock import MagicMock

from pypdf import PdfReader
from redis.exceptions import RedisError
from sqlalchemy import event

from admin_fixtures import login_admin
from app.extensions import db
from app.i18n import BUSINESS_ZONE
from app.models import AdminOwner, BusinessProfile, Membership, utcnow, utc_timestamp
from app.expenses import Expense
from app.payroll import Employee, GeneratedPayslip, Payslip
from app.presence import public_views, record_action, snapshot
from test_admin_dashboard import directory  # noqa: F401
from test_backend import app, register  # noqa: F401
from test_public_demo import start


def test_live_pages_ephemeral_counts_opt_out_and_identity(directory, monkeypatch):
    directory.config.update(TRUST_PROXY=True, RENDER_EXTERNAL_HOSTNAME="joju-test.onrender.com")
    client = directory.test_client()
    assert client.get("/admin/live").location == "/admin/login"
    owner = login_admin(directory)
    now = [1000]
    monkeypatch.setattr("app.presence.time", lambda: now[0])
    headers = {"X-Joju-Page": "1", "CF-Ray": "abc", "CF-IPCountry": "CH"}
    page = {"area": "home", "page": "a"*32, "visible": True}
    with directory.app_context():
        statements = []
        event.listen(db.engine, "before_cursor_execute", lambda *args: statements.append(1))
        for extra in ({"DNT": "1"}, {"Sec-GPC": "1"}, {"Sec-Fetch-Site": "cross-site"}):
            assert client.post("/presence", json=page, headers={**headers, **extra}).status_code == 204
        assert snapshot()["total"] == 0
        for _ in range(3):
            response = client.post("/presence", json=page, headers=headers)
            assert response.status_code == 204 and "Set-Cookie" not in response.headers
        assert client.post("/presence", json={**page, "path": "secret"}, headers=headers).status_code == 400
        assert client.post("/presence", json={**page, "area": "payroll"}, headers=headers).status_code == 400
        assert snapshot()["countries"] == [("Switzerland", 1)]
        assert not statements
        before = utcnow() - timedelta(minutes=8)
        db.session.get(AdminOwner, 1).last_seen = before
        db.session.commit()
    dashboard = owner.get("/admin/live")
    assert dashboard.status_code == 200 and "Switzerland" in dashboard.text
    assert page["page"] not in dashboard.text and "presence.js" not in dashboard.text
    assert "script-src 'none'" in dashboard.headers["Content-Security-Policy"]
    with directory.app_context():
        assert utc_timestamp(db.session.get(AdminOwner, 1).last_seen) == utc_timestamp(before)
        now[0] += 91
        assert snapshot()["total"] == 0
        client.post("/presence", json=page, headers={"X-Joju-Page": "1"})
        assert snapshot()["countries"] == [("Unknown", 1)]
        client.post("/presence", json={**page, "visible": False}, headers={"X-Joju-Page": "1"})
        assert snapshot()["total"] == 0


def test_daily_public_views_only_count_first_visible_signal(directory, monkeypatch):
    owner = login_admin(directory)
    client = directory.test_client()
    start = datetime(2026, 3, 28, 23, 59, tzinfo=BUSINESS_ZONE)
    now = [start.timestamp()]
    monkeypatch.setattr("app.presence.time", lambda: now[0])
    headers = {"X-Joju-Page": "1", "X-Joju-Opened": "1", "X-Joju-Source": "ai"}
    page = {"area": "home", "page": "b"*32, "visible": True}
    for extra in ({"DNT": "1"}, {"Sec-GPC": "1"}, {"Sec-Fetch-Site": "cross-site"}):
        assert client.post("/presence", json=page, headers={**headers, **extra}).status_code == 204
    for area, code in (("home", "gg"), ("docs", "se"), ("guides", "ai"), ("free", "unknown.example"),
                       ("account", "ai"), ("workspace", "ai"), ("trial", "ai")):
        response = client.post("/presence", json={**page, "area": area}, headers={**headers, "X-Joju-Source": code})
        assert response.status_code == 204 and "Set-Cookie" not in response.headers
    client.post("/presence", json={**page, "visible": False}, headers=headers)
    client.post("/presence", json=page, headers={"X-Joju-Page": "1", "X-Joju-Source": "ai"})
    with directory.app_context():
        assert public_views()["today"] == 4
        assert "unknown.example" not in str(directory.extensions["joju_presence"].daily)
        now[0] += 120  # Past Zurich midnight and the 90-second active window.
        assert snapshot()["total"] == 0
        views = public_views()
        assert views["today"] == 0 and views["yesterday"] == views["last_seven"] == 4
        assert views["areas"] == {"Homepage": 1, "Invoice maker": 1, "Guides": 1, "API guide": 1,
                                  "Work report": 0}
        assert views["sources"] == {"Google": 1, "Other search engines": 1, "AI assistants": 1,
                                    "LinkedIn": 0, "Community links": 0, "Partner links": 0, "Shared tools": 0,
                                    "Work report to invoice": 0, "GitHub tool links": 0}
    assert client.get("/admin/live").location == "/admin/login"
    report = owner.get("/admin/live").text
    assert "Public page views" in report and "0 active pages" in report and page["page"] not in report
    with directory.app_context():
        now[0] = (start + timedelta(days=7)).timestamp()
        assert public_views()["last_seven"] == 0 and public_views()["last_thirty"] == 4
        now[0] = (start + timedelta(days=30)).timestamp()
        assert public_views()["last_thirty"] == 0 and not directory.extensions["joju_presence"].daily


def test_editor_usage_counts_are_separate_and_cannot_report_exports(directory, monkeypatch):
    client = directory.test_client()
    owner = login_admin(directory)
    now = datetime(2026, 10, 26, 0, 5, tzinfo=BUSINESS_ZONE)
    monkeypatch.setattr("app.presence.time", now.timestamp)
    page = {"area": "free", "page": "f"*32, "visible": True}
    opened = {"X-Joju-Page": "1", "X-Joju-Opened": "1"}
    edit = {"X-Joju-Page": "1", "X-Joju-Editing": "1"}
    assert client.post("/presence", json=page, headers=opened).status_code == 204
    for extra in ({"DNT": "1"}, {"Sec-GPC": "1"}, {"Sec-Fetch-Site": "cross-site"}):
        assert client.post("/presence", json=page, headers={**edit, **extra}).status_code == 204
    for other in ({"area": "workspace"}, {"visible": False}):
        assert client.post("/presence", json={**page, **other}, headers=edit).status_code == 204
    assert client.post("/presence", json={**page, "action": "pdf"}, headers=edit).status_code == 400
    assert client.post("/presence", json=page, headers={**edit, "X-Joju-Action": "pdf"}).status_code == 204
    with directory.test_request_context():
        views = public_views()
        assert views["today"] == views["opens"]["today"] == views["actions"]["edit"]["today"] == 1
        assert views["actions"]["pdf"]["today"] == 0
        assert dict(directory.extensions["joju_presence"].daily[now.date()]) == {
            "free": 1, "action:edit": 1, "usage_version": 1,
        }
        assert views["action_days"] == 1
        for offset in (30, 29, 7, 6, 1, 0, 0):
            monkeypatch.setattr("app.presence.time", (now - timedelta(days=offset)).timestamp)
            record_action("pdf")
        record_action("unknown")
        views = public_views()
        assert views["actions"]["pdf"] == {"today": 2, "yesterday": 1, "last_seven": 4, "last_thirty": 6}
        assert views["last_thirty"] == 1 and views["week"][0][1:] == (1, 1, 2, 0)
        assert sum(views["sources"].values()) == 0
        assert "unknown" not in str(directory.extensions["joju_presence"].daily)
    assert "1 editor open · 2 PDFs generated" in owner.get("/admin/").text
    report = owner.get("/admin/live")
    assert report.status_code == 200 and "PDFs generated" in report.text
    assert "<td>2</td><td>4</td><td>6</td>" in report.text
    assert page["page"] not in report.text and "no-store" in report.headers["Cache-Control"]
    assert client.get("/admin/live").location == "/admin/login"


def test_usage_redis_only_gets_daily_action_and_failure_does_not_break_pdf(directory, monkeypatch):
    store = directory.extensions["joju_presence"]
    store.redis = MagicMock()
    pipe = store.redis.pipeline.return_value.__enter__.return_value
    now = datetime(2026, 3, 28, 23, 59, tzinfo=BUSINESS_ZONE)
    monkeypatch.setattr("app.presence.time", now.timestamp)
    with directory.test_request_context():
        record_action("pdf")
    key = "joju:public-views:v1:2026-03-28"
    pipe.hincrby.assert_called_once_with(key, "action:pdf", 1)
    pipe.hset.assert_called_once_with(key, "usage_version", 1)
    pipe.expireat.assert_called_once_with(key, int(datetime(2026, 4, 27, tzinfo=BUSINESS_ZONE).timestamp()))
    pipe.zadd.assert_not_called()
    pipe.execute.side_effect = RedisError()
    result = directory.test_client().post("/free/pdf", json={
        "number": "TEST-42", "business": {"name": "Sample"}, "customer": {"name": "Client"},
        "items": [{"name": "Service", "price": "40", "quantity": "1"}],
    })
    assert result.status_code == 200 and result.data.startswith(b"%PDF-")
    assert "Client" not in str(pipe.mock_calls)


def test_redis_view_totals_expire_at_zurich_midnight_and_fail_honestly(directory, monkeypatch):
    owner = login_admin(directory)
    client = directory.test_client()
    store = directory.extensions["joju_presence"]
    store.redis = MagicMock()
    pipe = store.redis.pipeline.return_value.__enter__.return_value
    now = datetime(2026, 3, 28, 23, 59, tzinfo=BUSINESS_ZONE)
    monkeypatch.setattr("app.presence.time", now.timestamp)
    headers = {"X-Joju-Page": "1", "X-Joju-Opened": "1"}
    page = {"area": "home", "page": "c"*32, "visible": True}
    assert client.post("/presence", json=page, headers=headers).status_code == 204
    key = "joju:public-views:v1:2026-03-28"
    pipe.hincrby.assert_called_once_with(key, "home", 1)
    pipe.expireat.assert_called_once_with(key, int(datetime(2026, 4, 27, tzinfo=BUSINESS_ZONE).timestamp()))
    pipe.execute.return_value = [{"home": "2", "source:ai": "1"}] + [{}] * 29
    with directory.app_context():
        views = public_views()
        assert views["today"] == 2 and pipe.hgetall.call_count == 30
        assert views["sources"]["AI assistants"] == 1
    # Prior view counts remain useful, but exports before rollout are unknown.
    pipe.execute.return_value = [{"usage_version": "1", "free": "1"}, {"free": "7"}] + [{}] * 28
    report = owner.get("/admin/live").text
    assert "Action totals start on 28 Mar 2026" in report
    assert 'Fri 27 Mar</th><td>7</td><td>7</td>' in report
    assert report.count('class="adm-highlight">—</td>') == 6
    pipe.execute.side_effect = RedisError()
    assert client.post("/presence", json=page, headers=headers).status_code == 503
    report = owner.get("/admin/live").text
    assert "Public page totals are temporarily unavailable" in report
    assert "No public page views recorded" not in report


def test_confidential_payroll_grant_and_revoke(app):
    c = register(app)
    with app.app_context():
        m = Membership.query.one()
        m.role, m.permissions = "editor", ["payroll"]
        db.session.commit()
    assert c.get("/payroll").status_code == 200
    assert c.get("/expenses").status_code == 403
    assert c.get("/statistics").status_code == 403
    assert c.get("/settings/api").status_code == 403
    emp = c.post("/api/payroll/employees", json={"name": "Staff", "salary": 5000})
    assert emp.status_code == 201
    payload = {"employee_id": emp.json["id"], "start": "2024-10-01", "end": "2024-10-31"}
    result = c.post("/api/payroll/generate", json=payload)
    assert result.status_code == 200
    with app.app_context():
        Membership.query.one().permissions = ["statistics", "expenses"]
        db.session.commit()
    assert c.get("/payroll").status_code == 403
    assert c.get("/payroll/generated/" + result.headers["X-Payslip-ID"] + ".pdf").status_code == 403
    assert c.post("/api/payroll/generate", json=payload).status_code == 403
    assert "payroll" not in c.get("/api/expenses?month=2026-10&currency=CHF").json


def test_payroll_only_landing_follows_company_country(app):
    from app.access import landing_url
    from flask import g
    register(app)
    with app.test_request_context("/"):
        m = Membership.query.one()
        m.role, m.permissions = "editor", ["payroll"]
        g.integration_membership = m
        assert landing_url() == "/payroll"
        company = BusinessProfile.query.one()
        company.details = dict(company.details, country="AT")
        assert landing_url() == "/workspaces"
        m.permissions = ["payroll", "statistics"]
        assert landing_url() == "/statistics"


def test_demo_financial_tools_cleanup_and_cross_session_history(app):
    a, b = start(app, "de"), start(app, "fr")
    people = a.get("/api/payroll").json["employees"]
    assert len(people) == 2 and {p["pay_type"] for p in people} == {"monthly", "hourly"}
    hourly = next(p for p in people if p["pay_type"] == "hourly")
    example = a.post("/api/payroll/calculate", json={
        "employee_id": hourly["id"], "start": "2026-10-01", "end": "2026-10-31",
    }).json
    assert example["gross"] == "3466.67" and example["reimbursement"] == "45.00"
    data = {"employee_id": people[0]["id"], "start": "2024-10-01", "end": "2024-10-31"}
    assert a.post("/api/payroll/calculate", json=data).status_code == 200
    pdf = a.post("/api/payroll/generate", json=data)
    assert pdf.status_code == 200 and len(PdfReader(BytesIO(pdf.data)).pages) == 1
    doc = "/payroll/generated/" + pdf.headers["X-Payslip-ID"] + ".pdf"
    assert b.get(doc).status_code == 404
    assert b.post("/api/payroll/generate", json=data).status_code == 404
    assert a.get("/statistics?view=business").status_code == 200
    assert a.post("/api/expenses/receipt-upload", json={}).status_code == 403
    assert a.post("/api/settings/keys", json={"scope": "payroll"}).status_code == 403
    invoice = a.get("/api/invoices").json[0]
    assert a.post(f"/api/invoices/{invoice['id']}/archive", json={"version": invoice["version"]}).status_code == 200
    assert a.post("/demo/leave").status_code == 303
    assert b.get("/api/payroll").status_code == 200
    assert b.post("/demo/leave").status_code == 303
    with app.app_context():
        assert not any(model.query.count() for model in (Employee, Payslip, GeneratedPayslip, Expense))


def test_authenticated_asset_cannot_reset_workspace_session(app):
    browser = register(app)
    with browser.session_transaction() as state:
        assert state.permanent and state.get("csrf_token")
    asset = browser.get("/static/app.js")
    assert asset.status_code == 200 and "Set-Cookie" not in asset.headers
    assert "Set-Cookie" not in browser.get("/api/profile").headers


def test_public_presence_does_not_include_context_or_document_data(app):
    c = app.test_client()
    for path, area in (("/", "home"), ("/api-docs", "docs"), ("/free", "free"), ("/login", "account"),
                       ("/vat-calculator", "guides"), ("/qr-invoice", "guides")):
        html = c.get(path, follow_redirects=True).text
        assert re.search(r'presence.js" data-area="' + area + r'"', html)
    script = c.get("/static/presence.js").text
    assert "credentials: 'omit'" in script and "referrerPolicy: 'no-referrer'" in script
    for key in ("sessionStorage", "localStorage", "navigator.geolocation", "window.location", "document.cookie"):
        assert key not in script
