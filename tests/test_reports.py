"""Reporting tests never use the development database."""

from joju_mailbox import verified_post
import csv
from datetime import date, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect

from app import create_app
from app.extensions import db
from app.i18n import business_today
from app.models import Invoice
from app.reports import intervals


@pytest.fixture
def reporting_app():
    app = create_app({
        "TESTING": True, "DEMO_MODE": True, "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False,
    })
    with app.app_context():
        db.create_all()
        seeded = app.test_cli_runner().invoke(args=["seed-demo"])
        assert seeded.exit_code == 0, seeded.exception
    yield app
    with app.app_context():
        db.engine.dispose()


def demo(app):
    client = app.test_client()
    assert client.post("/login", data={"demo": "1"}).status_code == 302
    return client


def csv_rows(client, params=None):
    response = client.get("/statistics/export.csv", query_string=params)
    assert response.status_code == 200
    return list(csv.DictReader(StringIO(response.data.decode("utf-8-sig"))))


@pytest.mark.parametrize("days", [1, 2, 14, 60, 90, 92, 366, 900, 4600, 20000])
def test_periods_cover_dates_once(days):
    first = date(2024, 2, 29)
    last = first + timedelta(days=days - 1)
    periods = list(intervals(first, last))
    assert len(periods) <= 14
    assert periods[0][0] == first and periods[-1][1] == last
    assert all(previous[1] + timedelta(days=1) == current[0] for previous, current in zip(periods, periods[1:]))


def test_reports_group_currencies_and_exclude_quotes_and_drafts(reporting_app):
    c = demo(reporting_app)
    rows = csv_rows(c)
    assert len(rows) == 7
    assert len(csv_rows(c, {"currency": "CHF"})) == 6
    assert {r["Currency"] for r in rows} == {"CHF", "EUR"}
    html = c.get("/statistics?currency=EUR").get_data(as_text=True)
    assert "INV-1045" in html and "INV-1044" not in html and "1,448.54" in html
    assert c.get("/statistics?currency=XYZ").status_code == 422
    assert c.get("/statistics/export.csv?start=2026-12-31&end=2026-01-01").status_code == 422
    assert c.get("/statistics/export.zip?start=2000-01-01&end=2000-01-01").status_code == 404
    assert c.post("/api/invoices/7/cancel", json={"reason": "Duplicate"}).status_code == 200
    assert len(csv_rows(c)) == 6
    included = csv_rows(c, {"cancelled": 1})
    assert len(included) == 7
    assert next(r for r in included if r["Status"] == "cancelled")["Balance"] == "0.00"


def test_zip_inclusive_range_real_pdf_and_tenant_isolation(reporting_app):
    client = reporting_app.test_client()
    assert client.get("/statistics").status_code == 302
    assert client.get("/statistics/export.zip").status_code == 302
    verified_post(client, "/register", data={
        "name": "Sam", "company": "Example", "email": "sam@example.test", "password": "example-pass",
    })
    assert client.get("/statistics/export.csv?organization_id=1").status_code == 404
    assert client.get("/statistics/export.zip?organization_id=1").status_code == 404
    c = demo(reporting_app)
    dates = sorted(r["Issue date"] for r in csv_rows(c))
    response = c.get("/statistics/export.zip", query_string={"start": dates[2], "end": dates[3]})
    assert response.status_code == 200 and response.mimetype == "application/zip"
    assert "attachment" in response.headers["Content-Disposition"]
    with ZipFile(BytesIO(response.data)) as archive:
        assert len(archive.namelist()) == 2 and archive.testzip() is None
        assert [p[:10] for p in archive.namelist()] == dates[2:4]
        assert all(archive.read(p).startswith(b"%PDF-") for p in archive.namelist())


def test_csv_formula_protection(reporting_app):
    c = demo(reporting_app)
    with reporting_app.app_context():
        invoice = Invoice.query.filter_by(number="INV-1045").one()
        invoice.customer = {**invoice.customer, "name": "=1+1"}
        db.session.commit()
    assert csv_rows(c, {"currency": "EUR"})[0]["Customer"] == "'=1+1"


@pytest.mark.parametrize("width", [390, 1440])
def test_report_browser(page, live_url, width):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(8000)
    page.set_viewport_size({"width": width, "height": 880})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices")
    page.get_by_role("link", name="Statistics & export").click()
    expect(page.locator(".rp-register tbody tr")).to_have_count(6)
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator(".rp-bucket").first.click()
    expect(page.locator(".rp-tip").first).to_be_visible()
    page.locator(".rp-range select[name=currency]").select_option("EUR")
    picked = (business_today() - timedelta(days=17)).isoformat()
    for field in ("start", "end"):
        page.locator(f"input[type=date][name={field}]").fill(picked)
    page.get_by_role("button", name="Apply").click()
    expect(page.locator(".rp-register tbody tr")).to_have_count(1)
    expect(page.locator(".rp-register tbody tr")).to_contain_text("INV-1045")
    page.get_by_role("button", name="Export").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.locator("output")).to_have_text("1")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Download PDFs").click()
    path = Path(download.value.path())
    with ZipFile(path) as archive:
        assert len(archive.namelist()) == 1 and "INV-1045" in archive.namelist()[0]
    assert not errors, errors
