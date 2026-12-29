"""Income and expense reports. Only real documents count, one currency at a time."""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect
from pypdf import PdfReader

from app.business_report import business_data
from app.extensions import db
from app.i18n import business_today
from app.models import Membership
from app.reports import presets
from app.services import get_profile
from test_backend import app, draft, register  # noqa: F401
from test_management import workspace  # noqa: F401

VIEW = "/statistics"
PDF = "/statistics/business.pdf"
XLSX = "/statistics/business.xlsx"
DATES = {"view": "business", "start": "2026-01-01", "end": "2026-03-31", "currency": "CHF"}
RENT = {"label": "Office rent", "supplier": "Example Properties", "category": "premises",
        "start_date": "2026-01-31", "frequency": "monthly", "amount": "108.10",
        "vat": "8.10", "currency": "CHF"}


def sale(c, day):
    document = draft(c)
    path = f'/api/invoices/{document["id"]}'
    updated = c.put(path, json={
        "version": document["version"], "customer": {"name": "Sales client"},
        "issue_date": day.isoformat(), "due_date": (day + timedelta(days=20)).isoformat(),
        "items": [{"name": "Consulting", "price": "216.20",
                   "taxes": [{"name": "MWST", "rate": "8.1"}]}], "tax_inclusive": True,
    })
    assert updated.status_code == 200, updated.text
    issued = c.post(path + "/issue", json={"version": updated.json["version"]})
    assert issued.status_code == 200, issued.text
    return path, issued.json


def payroll(c):
    employee = c.post("/api/payroll/employees", json={"name": "Highly Confidential", "salary": "5000"})
    assert employee.status_code == 201, employee.text
    data = {"month": "2026-01", "entries": [{"employee_id": employee.json["id"]}]}
    preview = c.post("/api/payroll/preview", json=data)
    assert preview.status_code == 200, preview.text
    assert "5,320.00" not in c.get(VIEW, query_string=DATES).text
    confirmed = c.post("/api/payroll/confirm", json={**data, "token": preview.json["token"]})
    assert confirmed.status_code == 201, confirmed.text
    return confirmed.json["payslips"][0]["id"]


def pdf_text(response):
    assert response.status_code == 200 and response.mimetype == "application/pdf"
    pdf = PdfReader(BytesIO(response.data))
    assert all(round(p.mediabox.width) == 595 and round(p.mediabox.height) == 842 for p in pdf.pages)
    return " ".join(p.extract_text() for p in pdf.pages)


def test_reports_net_actual_sales_month_end_costs_and_voided_payroll(app):
    c = register(app)
    assert c.post("/api/expenses", json=RENT).status_code == 201
    foreign = dict(RENT, currency="EUR", label="Foreign item")
    assert c.post("/api/expenses", json=foreign).status_code == 201
    draft(c)
    draft(c, kind="quote")
    path, _ = sale(c, date(2026, 1, 11))
    assert c.post(path + "/payments", json={"amount": "20"}).status_code == 200
    cancelled, _ = sale(c, date(2026, 1, 2))
    assert c.post(cancelled + "/cancel", json={"reason": "Duplicate"}).status_code == 200
    slip = payroll(c)
    with c:
        result = c.get(VIEW, query_string=DATES)
        assert result.status_code == 200
        assert "5,620.00" in result.text and "Highly Confidential" not in result.text
        assert "Foreign item" not in result.text
        data = business_data(date(2026, 1, 1), date(2026, 3, 31), "CHF", get_profile())
        assert data["taxes"] == [("MWST", "8.1", Decimal("16.2"))]
        assert data["income"].net == 200 and data["costs"].tax == Decimal("24.3")
        assert len(data["entries"]) == 5 and data["result"] == -5420
        assert [m.result for m in data["months"]] == [-5220, -100, -100]
    partial = c.get(VIEW, query_string=dict(DATES, end="2026-01-30")).text
    assert "5,320.00" not in partial and "Office rent" not in partial
    foreign = c.get(VIEW, query_string=dict(DATES, currency="EUR")).text
    assert "Foreign item" in foreign and "Office rent" not in foreign and "5,320.00" not in foreign
    text = pdf_text(c.get(PDF, query_string=DATES))
    assert "MWST" in text and "5,620.00" in text and "Highly Confidential" not in text
    assert c.post(f"/api/payroll/{slip}/void", json={"reason": "Correction"}).status_code == 200
    corrected = c.get(VIEW, query_string=DATES).text
    assert "5,320.00" not in corrected and "300.00" in corrected


def test_reminder_fee_counts_once_in_its_own_period(app):
    c = register(app)
    today = business_today()
    previous = today - timedelta(days=60)
    path, invoice = sale(c, previous)
    assert c.post(path + "/reminders", json={"version": invoice["version"], "level": 1, "fee": "5.50"}).status_code == 201
    with c:
        c.get(VIEW)
        for start, end, net in [(previous, previous, "200"), (today, today, "5.50"), (previous, today, "205.50")]:
            report = business_data(start, end, "CHF", get_profile())
            assert report["income"].net == Decimal(net)


def test_excel_typed_rows_all_pages_and_untrusted_text(app):
    c = register(app)
    dangerous = dict(RENT, label="=12345+1", supplier="https://example.test",
                     start_date="2025-01-31", amount="100", vat="")
    assert c.post("/api/expenses", json=dangerous).status_code == 201
    dates = dict(DATES, start="2025-01-01")
    second = c.get(VIEW, query_string=dict(dates, page=2)).text
    assert "2 / 2" in second and "=12345+1" in second and "without a recorded VAT amount" in second
    response = c.get(XLSX, query_string=dates)
    assert response.status_code == 200 and "2025-01-01_2026-03-31_CHF" in response.headers["Content-Disposition"]
    with ZipFile(BytesIO(response.data)) as archive:
        assert archive.testzip() is None
        assert b"=12345+1" in archive.read("xl/sharedStrings.xml")
        for sheet in range(1, 6):
            xml = ET.fromstring(archive.read(f"xl/worksheets/sheet{sheet}.xml"))
            assert xml.find(".//{*}f") is None and xml.find(".//{*}hyperlink") is None
        assert xml.find(".//{*}autoFilter").attrib["ref"] == "A4:J19"
        assert xml.find(".//{*}c[@r='A5']/{*}v").text.isdigit()
        assert xml.find(".//{*}c[@r='I5']/{*}v") is None
        assert Decimal(xml.find(".//{*}c[@r='J5']/{*}v").text) == 100


def test_business_report_isolation_permissions_and_demo(app):
    c = register(app)
    assert c.post("/api/expenses", json=RENT).status_code == 201
    payroll(c)
    other = register(app, "other@example.test")
    assert "Office rent" not in other.get(VIEW, query_string=DATES).text
    assert "5,320.00" not in other.get(VIEW, query_string=DATES).text
    assert other.get(XLSX, query_string=dict(DATES, workspace="1")).status_code == 409
    demo = app.test_client()
    assert demo.post("/demo").status_code == 303
    for path in (VIEW, PDF, XLSX):
        response = demo.get(path, query_string=DATES)
        assert response.status_code == 200
        assert b"Highly Confidential" not in response.data
    for role, grant in (("editor", ["statistics"]), ("editor", ["expenses"]),
                        ("editor", ["statistics", "expenses"]), ("viewer", None)):
        with app.app_context():
            member = Membership.query.order_by(Membership.user_id).first()
            member.role = role
            member.permissions = grant
            db.session.commit()
        if grant and len(grant) == 1:
            for path in (VIEW, PDF, XLSX):
                assert c.get(path, query_string=DATES).status_code == 403
        else:
            html = c.get(VIEW, query_string=DATES)
            assert html.status_code == 200 and "Office rent" in html.text and "Payroll excluded" in html.text
            assert "5,320.00" not in html.text
            with ZipFile(BytesIO(c.get(XLSX, query_string=DATES).data)) as archive:
                assert b"Payroll excluded" in archive.read("xl/sharedStrings.xml")
                assert b"Highly Confidential" not in archive.read("xl/sharedStrings.xml")
                assert b"5320" not in archive.read("xl/worksheets/sheet5.xml")
            assert "5,320.00" not in pdf_text(c.get(PDF, query_string=DATES))


def test_period_bounds_and_all_languages(app):
    c = register(app)
    assert presets(date(2026, 2, 1))["lastquarter"] == (date(2025, 10, 1), date(2025, 12, 31))
    assert c.get(VIEW, query_string=dict(DATES, start="2000-01-01")).status_code == 422
    assert c.get(PDF, query_string=dict(DATES, currency="XYZ")).status_code == 422
    assert c.get("/statistics/business.csv").status_code == 404
    for language, label in [("en", "Monthly totals"), ("de", "Monatsübersicht"),
                            ("fr", "Totaux mensuels"), ("it", "Totali mensili")]:
        assert c.put("/api/profile", json={"language": language}).status_code == 200
        assert label in c.get(VIEW, query_string=DATES).text
        with ZipFile(BytesIO(c.get(XLSX, query_string=DATES).data)) as archive:
            assert label in archive.read("xl/workbook.xml").decode()


@pytest.mark.parametrize("width", [320, 1440])
def test_income_expense_browser(workspace, live_url, width):
    page = workspace
    page.set_default_timeout(15000)
    page.set_viewport_size({"width": width, "height": 880})
    page.emulate_media(color_scheme="dark" if width == 320 else "light")
    page.goto(live_url + "/statistics")
    page.locator(".rp-tabs").get_by_role("link", name="Income & expenses").click()
    expect(page.locator(".rp-entries tbody tr")).to_have_count(6)
    page.locator(".rp-basis summary").click()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    # On day 90 of a quarter the default 90-day range already covers the quarter.
    page.locator("#rp-period").select_option("month")
    expect(page.locator("#rp-export")).to_be_disabled()
    page.locator(".rp-range .btn").click()
    page.wait_for_url("**/statistics?start=*&view=business")
    expect(page.locator(".rp-business")).to_be_visible()
    expect(page.locator("#rp-export")).to_be_enabled()
    page.locator("#rp-export").click()
    with page.expect_download() as download:
        page.get_by_role("dialog").get_by_role("button", name="Excel").click()
    assert download.value.suggested_filename.endswith("CHF.xlsx")
