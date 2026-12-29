"""New API permissions are explicit and independent of the browser identity."""
import json
import re
from io import BytesIO
from zipfile import ZipFile

from pypdf import PdfReader

from app.payroll import GeneratedPayslip
from app.integrations import ApiKey, _hash
from app.expenses import Expense
from app.models import AuditEvent
from test_backend import app, register  # noqa: F401
from test_integrations import BODY, INVOICES, KEYS, headers
from test_payroll import confirm, employee, review


def credentials(c, scope, **extra):
    r = c.post(KEYS, json={"name": "Sample", "scope": scope, **extra})
    assert r.status_code == 201, r.json
    assert r.json["key"]["scope"] == scope
    return headers(r.json["secret"])


COSTS = "/api/v1/expenses"
STATEMENT = "/api/v1/payroll/payslip.pdf"
REPORT = "/api/v1/reports/business."
RENT = {"label": "Studio rent", "currency": "CHF", "amount": "100.00", "category": "premises",
        "frequency": "monthly", "start_date": "2026-01-31"}
DATES = "?start=2026-01-01&end=2026-01-31&currency=CHF"


def test_new_scopes_are_exclusive_and_revocable(app):
    user = register(app)
    for attrs in [{"scope": "payroll", "can_issue": True}, {"scope": "reports", "can_reconcile": True},
                  {"scope": "expenses", "can_manage": True}, {"scope": "all"}]:
        assert user.post(KEYS, json=dict(name="bad", **attrs)).status_code == 422
    for scope in ("invoices", "bank", "reports", "expenses", "payroll"):
        auth = credentials(user, scope)
        with app.app_context():
            stored = ApiKey.query.filter_by(scope=scope).one()
            legacy_hash = _hash(auth["Authorization"].split()[1])
            assert (stored.token_hash == legacy_hash) == (scope in {"bank", "invoices"})
        if scope != "invoices":
            assert user.post(INVOICES, headers=auth, json=BODY).status_code == 403
        if scope != "expenses":
            assert user.post(COSTS, headers=auth, json=RENT).status_code == 403
        if scope != "reports":
            assert user.get(REPORT + "pdf" + DATES, headers=auth).status_code == 403
        if scope != "payroll":
            assert user.post(STATEMENT, headers=auth, json={}).status_code == 403
        if scope != "bank":
            assert user.get("/api/v1/bank-imports", headers=auth).status_code == 403
        key = user.get(KEYS).json[0]
        assert user.delete(f"{KEYS}/{key['id']}").status_code == 200
        assert user.post(STATEMENT, headers=auth, json={}).status_code == 401
    assert user.post(STATEMENT, json={}).status_code == 401


def test_expense_replays_and_report_key_has_no_payroll_or_files(app):
    user = register(app)
    other = register(app, "other@work.test")
    p = employee(user)
    confirm(user, review(user, p["id"])[0])
    auth = credentials(user, "expenses")
    first = other.post(COSTS, headers=auth, json=RENT)
    assert first.status_code == 201, first.json
    again = user.post(COSTS, headers=auth, json=RENT)
    assert again.status_code == 200 and again.json == first.json
    assert other.post(COSTS, headers=auth, json=dict(RENT, amount=200)).status_code == 409
    assert user.post(COSTS, headers=auth, json=dict(RENT, receipt_id=1)).status_code == 422
    assert user.get(COSTS, headers=auth).status_code == 422
    for month, day in (("2026-01", "31"), ("2026-02", "28")):
        r = other.get(COSTS + "?month=" + month + "&currency=CHF", headers=auth)
        assert r.status_code == 200
        assert "payroll" not in r.json and r.json["total"] == "100"
        assert r.json["rows"][0]["day"] == month + "-" + day
    report = credentials(user, "reports")
    assert other.get(REPORT + "xlsx", headers=report).status_code == 422
    pdf = other.get(REPORT + "pdf" + DATES, headers=report)
    assert pdf.status_code == 200
    contents = PdfReader(BytesIO(pdf.data)).pages[0].extract_text()
    assert "100.00" in contents and "5,320.00" not in contents
    result = other.get(REPORT + "xlsx" + DATES, headers=report)
    with ZipFile(BytesIO(result.data)) as book:
        strings = book.read("xl/sharedStrings.xml")
        assert b"Studio rent" in strings and b"Anna Meier" not in strings
        assert b"5320" not in book.read("xl/worksheets/sheet5.xml")
    assert not other.get("/api/expenses?month=2026-01&currency=CHF").json["rows"]
    with app.app_context():
        assert Expense.query.count() == 1


def test_payslip_is_in_memory_only_and_cannot_cross_company(app):
    user = register(app)
    other = register(app, "other@work.test")
    p = employee(user, language="en")
    data = {"employee_id": p["id"], "start": "2024-10-10", "end": "2024-10-13", "pay_type": "hourly",
            "hourly_rate": "50", "hours": "12",
            "deductions": [{"label": "Union", "kind": "percent", "value": "2.5"},
                           {"label": "Pension", "kind": "fixed", "value": "100"}]}
    auth = credentials(user, "payroll")
    wrong = credentials(other, "payroll")
    assert user.post(STATEMENT, headers=wrong, json=data).status_code == 404
    r = other.post(STATEMENT, headers=auth, json=data)
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    assert "no-store" in r.headers["Cache-Control"]
    copy = PdfReader(BytesIO(r.data)).pages[0].extract_text()
    assert "485.00" in copy and "Anna Meier" in copy
    with app.app_context():
        assert GeneratedPayslip.query.count() == 0


def test_published_payslip_examples_reuse_private_defaults_without_changing_them(app):
    owner = register(app)
    number = "756.0000.0000.02"
    person = employee(owner, language="en", pay_type="hourly", hourly_rate="30", hours="20",
                      ahv_number=number, supplement="100", allowances="25", reimbursement="15",
                      thirteenth=True, vacation_rate="10", holiday_rate="5",
                      deductions=[{"kind": "fixed", "label": "Pension", "value": "120"}])
    key = credentials(owner, "payroll")
    api = app.test_client()
    guide = api.get("/api-docs?lang=en").text.split('<section id="payroll">')[1].split("</section>")[0]
    saved, adjusted = [json.loads(body) for body in re.findall(r'({"employee_id":.*?})</code>', guide, re.S)]
    assert set(saved) == {"employee_id", "start", "end"}
    assert saved["employee_id"] == adjusted["employee_id"]

    def download(data):
        response = api.post(STATEMENT, headers=key, json=dict(data, employee_id=person["id"]))
        assert response.status_code == 200 and response.mimetype == "application/pdf"
        assert "X-Payslip-ID" not in response.headers
        text = " ".join(page.extract_text() for page in PdfReader(BytesIO(response.data)).pages)
        assert number not in text and number.replace(".", "") not in text
        return text

    # CHF 600 plus separate 13th salary, vacation, holiday, supplement and family allowance.
    original = download(saved)
    assert "865.00" in original and "760.00" in original
    assert "3,115.00" in download(adjusted)
    reset = dict(saved, supplement=0, allowances=0, reimbursement=0,
                 thirteenth=False, vacation_rate=0, holiday_rate=0)
    assert "480.00" in download(reset)
    assert download(saved) == original
    blocked = api.post(STATEMENT, headers=key, json=dict(saved, employee_id=person["id"], ahv_number=number))
    assert blocked.status_code == 422 and number not in blocked.text
    assert owner.get(f"/api/payroll/employees/{person['id']}/history").json == []
    with app.app_context():
        events = AuditEvent.query.filter_by(action="payslip_api_download").all()
        assert len(events) == 4
        assert all(set(event.details) == {"employee_id", "api_key_id"} for event in events)


def test_invoice_filing_requires_explicit_grant_and_original_key(app):
    user = register(app)
    client = app.test_client()
    old = credentials(user, "invoices")
    admin = credentials(user, "invoices", can_manage=True, can_issue=True)
    draft = client.post(INVOICES, json=BODY, headers=old).json
    url = f"{INVOICES}/{draft['id']}"
    assert client.delete(url, json={"version": draft["version"]}, headers=old).status_code == 403
    assert client.delete(url, json={"version": draft["version"]}, headers=admin).status_code == 404
    doc = client.post(INVOICES, json={**BODY, "issue": True}, headers=admin).json
    url = f"{INVOICES}/{doc['id']}"
    assert doc["filing"] == "active"
    for action, expected in (("/archive", "archived"), ("/restore", "active"), ("", "trash"), ("/restore", "active")):
        result = (client.post if action else client.delete)(url + action, headers=admin, json={"version": doc["version"]})
        assert result.status_code == 200, result.json
        assert result.json["filing"] == expected and result.json["version"] > doc["version"]
        doc = result.json
