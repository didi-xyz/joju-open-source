"""Drilling into the invoice register must carry the same scope to every export."""

from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect

from app.extensions import db
from app.i18n import business_today
from app.models import Invoice
from test_reports import csv_rows, demo, reporting_app  # noqa: F401


def test_invoice_register_and_exports_agree_on_payment_status(reporting_app):
    client = demo(reporting_app)
    groups = {
        "paid": {"INV-1041", "INV-1043", "INV-1046"},
        "partial": {"INV-1044"},
        "overdue": {"INV-1042"},
        "open": {"INV-1042", "INV-1047"},
        "received": {"INV-1041", "INV-1043", "INV-1044", "INV-1046"},
        "outstanding": {"INV-1042", "INV-1044", "INV-1047"},
    }
    for focus, numbers in groups.items():
        params = {"currency": "CHF", "status": focus}
        assert {row["Invoice"] for row in csv_rows(client, params)} == numbers
        report = client.get("/statistics", query_string=params)
        assert report.status_code == 200
        body = report.text.split("<tbody>")[1].split("</tbody>")[0]
        assert body.count("<tr>") == len(numbers) and all(n in body for n in numbers)
        if focus == "received":
            assert "<small>Received</small>1,200.00" in body
        assert f'name="status" value="{focus}"' in report.text
        assert f"<output>{len(numbers)}</output>" in report.text
    response = client.get("/statistics/export.zip?status=outstanding&currency=CHF")
    assert "CHF_outstanding.zip" in response.headers["Content-Disposition"]
    with ZipFile(BytesIO(response.data)) as archive:
        assert {path.split("_")[1] for path in archive.namelist()} == groups["outstanding"]
    assert len(csv_rows(client, {"status": "outstanding", "currency": "all"})) == 4
    for path in ("/statistics", "/statistics/export.csv", "/statistics/export.zip"):
        assert client.get(path + "?status=unknown").status_code == 422
        assert client.get(path + "?status=paid&workspace=9999").status_code == 409


def test_pagination_keeps_period_workspace_and_filter(reporting_app, monkeypatch):
    monkeypatch.setattr("app.reports.PAGE_SIZE", 2)
    client = demo(reporting_app)
    first = client.get("/statistics?status=outstanding&currency=CHF")
    link = first.text.split('class="rp-pages">', 1)[1].split('href="', 1)[1].split('"', 1)[0].replace("&amp;", "&")
    assert all(key in link for key in ("status=outstanding", "currency=CHF", "start=", "end=", "workspace=", "page=2"))
    last = client.get(link).text
    assert "2 / 2" in last and "INV-1042" in last
    assert "INV-1047" not in last and "<output>3</output>" in last


def test_overdue_includes_partial_receipts_and_outstanding_reminder_fees(reporting_app):
    client = demo(reporting_app)
    with reporting_app.app_context():
        overdue = Invoice.query.filter_by(number="INV-1044").one()
        overdue.due_date = business_today() - timedelta(days=1)
        with_fee = Invoice.query.filter_by(number="INV-1041").one()
        with_fee.reminder_fees = Decimal("8")
        with_fee.fees_paid = Decimal("3")
        db.session.commit()
    rows = csv_rows(client, {"status": "overdue"})
    assert {row["Invoice"] for row in rows} == {"INV-1041", "INV-1042", "INV-1044"}
    assert next(r for r in rows if r["Invoice"] == "INV-1041")["Balance"] == "5.00"
    partial = csv_rows(client, {"status": "partial"})
    assert {row["Invoice"] for row in partial} == {"INV-1041", "INV-1044"}
    assert all((row["Payment status"], row["Overdue"], row["Status"]) == ("partial", "1", "overdue")
               for row in partial)
    report = client.get("/statistics?status=partial")
    assert report.text.count("Overdue · Partially paid") == 2
    with ZipFile(BytesIO(client.get("/statistics/export.zip?status=partial").data)) as archive:
        assert {path.split("_")[1] for path in archive.namelist()} == {"INV-1041", "INV-1044"}
    assert client.post("/api/invoices/7/cancel", json={"reason": "Duplicate"}).status_code == 200
    assert {row["Invoice"] for row in csv_rows(client, {"status": "open", "cancelled": "1"})} == {"INV-1042", "INV-1045"}


def test_partial_payment_does_not_hide_lateness_or_double_count(reporting_app):
    client = demo(reporting_app)
    url = "/api/invoices/2"
    invoice = client.get(url).json
    assert invoice["is_overdue"] and invoice["payment_state"] == "open"
    started = client.post(url + "/payments", json={"amount": "250"}).json
    assert started["status"] == "overdue" and started["is_overdue"] and started["payment_state"] == "partial"
    row, = csv_rows(client, {"status": "overdue"})
    assert row["Balance"] == started["totals"]["balance"]
    assert row["Balance"] == str(Decimal(row["Total"]) - Decimal("250"))
    settled = client.post(url + "/payments", json={"amount": row["Balance"]}).json
    assert settled["payment_state"] == "paid" and not settled["is_overdue"]
    assert client.get("/statistics/export.csv?status=overdue").status_code == 404
    assert [row["Invoice"] for row in csv_rows(client, {"status": "partial"})] == ["INV-1044"]


@pytest.mark.parametrize("width", [320, 1366])
def test_partial_overdue_badges_and_balances(page, live_url, width):
    page.set_viewport_size({"width": width, "height": 820})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices/2")
    page.get_by_role("button", name="Record payment").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Amount").fill("250")
    dialog.get_by_role("button", name="Record payment").click()
    expect(page.locator(".mg-head .mg-status")).to_have_text("Overdue · Partially paid")
    balance = page.locator(".mg-balance dd").inner_text()
    page.goto(live_url + "/invoices?status=partial")
    expect(page.locator("tbody tr")).to_have_count(2)
    row = page.locator("tbody tr", has_text="INV-1042")
    expect(row).to_contain_text("Overdue · Partially paid")
    expect(row).to_contain_text(balance)
    page.get_by_label("Filter by status").select_option("overdue")
    expect(page.locator("tbody tr")).to_have_count(1)
    expect(row).to_contain_text(balance)
    expect(page.locator(".mg-stat.overdue")).to_contain_text(balance)
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.goto(live_url + "/statistics?status=partial")
    expect(page.locator(".rp-choice", has_text="Partially paid")).to_contain_text("2")
    expect(page.locator(".rp-late")).to_contain_text("1")
    expect(page.locator("tbody tr", has_text="INV-1042")).to_contain_text("Overdue · Partially paid")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")


@pytest.mark.parametrize("width", [320, 1366])
def test_payment_status_browser(page, live_url, width):
    page.set_viewport_size({"width": width, "height": 820})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/statistics?currency=CHF")
    export = page.locator("#rp-export")
    currency = page.locator(".rp-range select[name=currency]")
    currency.select_option("EUR")
    expect(export).to_be_disabled()
    expect(page.locator(".rp-pending")).to_be_visible()
    currency.select_option("CHF")
    expect(export).to_be_enabled()
    expect(page.locator(".rp-pending")).to_be_hidden()
    page.get_by_role("link", name="Outstanding", exact=True).click()
    expect(page.locator(".rp-register tbody tr")).to_have_count(3)
    assert "status=outstanding" in page.url and "workspace=" in page.url
    assert page.locator(".main-scroll").evaluate("e => e.scrollWidth <= e.clientWidth")
    export.click()
    dialog = page.get_by_role("dialog")
    selector = dialog.locator("select[name=currency]")
    expect(selector).to_have_value("CHF")
    expect(dialog.locator("output")).to_have_text("3")
    selector.select_option("all")
    expect(dialog.locator("output")).to_have_text("4")
    selector.select_option("CHF")
    with page.expect_download() as download:
        dialog.get_by_role("button", name="CSV").click()
    assert "CHF_outstanding.csv" in download.value.suggested_filename
    assert len(download.value.path().read_text(encoding="utf-8-sig").splitlines()) == 4
    page.locator(".rp-choice", has_text="Overdue").click()
    expect(page.locator(".rp-register tbody tr")).to_have_count(1)
    page.get_by_role("link", name="Show all invoices").click()
    expect(page.locator(".rp-register tbody tr")).to_have_count(6)
