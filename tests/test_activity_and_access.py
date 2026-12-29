"""Opt-in payroll rights, disposable sample companies and private guest sessions."""
from io import BytesIO

from pypdf import PdfReader

from app.expenses import Expense
from app.extensions import db
from app.models import BusinessProfile, Membership
from app.payroll import Employee, GeneratedPayslip, Payslip
from test_backend import app, register  # noqa: F401
from test_public_demo import start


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


def test_public_pages_do_not_load_visitor_tracking(app):
    client = app.test_client()
    for path in ("/", "/api-docs", "/free", "/login", "/vat-calculator", "/qr-invoice"):
        response = client.get(path, follow_redirects=True)
        assert response.status_code == 200
        assert "presence.js" not in response.text
    assert client.get("/static/presence.js").status_code == 404
    assert client.post("/presence", json={}).status_code == 404
