"""Inspect real Office Open XML output without requiring a spreadsheet application."""

from joju_mailbox import verified_post
from datetime import date
from decimal import Decimal
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from app import create_app
from app.extensions import db
from app.models import Membership
from app.workbooks import workbook

EXPORT = "/customers/export.xlsx"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def extract(content):
    with ZipFile(BytesIO(content)) as archive:
        assert archive.testzip() is None
        assert not any("externalLinks" in path for path in archive.namelist())
        workbook_xml = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        title = workbook_xml.find(f"{NS}sheets/{NS}sheet").get("name")
        strings = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
        texts = ["".join(s.itertext()) for s in strings]
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert not list(sheet.iter(NS + "f"))
        assert not list(sheet.iter(NS + "hyperlink"))
        assert sheet.find(f".//{NS}pane").get("state") == "frozen"
        cells = {}
        for cell in sheet.iter(NS + "c"):
            value = cell.findtext(NS + "v")
            if value is not None:
                cells[cell.get("r")] = texts[int(value)] if cell.get("t") == "s" else Decimal(value)
        return title, cells, sheet.find(NS + "autoFilter").get("ref")


@pytest.fixture
def application():
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False,
        "SECRET_KEY": "isolated-export-tests", "WTF_CSRF_ENABLED": False,
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def register(app, name="store", language="en"):
    client = app.test_client()
    assert verified_post(client, f"/register?lang={language}", data={
        "name": name, "email": name + "@example.test", "company": name, "password": "excel-test-pass",
    }).status_code == 302
    return client


def test_excel_column_types_and_safety():
    content = workbook("Receipts", ["Date", "Gross", "VAT", "Note", "Reference", "Month"], [
        (date(2026, 1, 3), Decimal("129.05"), Decimal("0.005"), "=1+1", "https://example.test", "2026-01"),
    ])
    title, cells, extent = extract(content)
    assert title == "Receipts" and extent == "A1:F2"
    assert isinstance(cells["A2"], Decimal)
    assert cells["B2"] == Decimal("129.05") and cells["C2"] == Decimal("0.005")
    assert [cells[k] for k in ("D2", "E2", "F2")] == ["=1+1", "https://example.test", "2026-01"]


@pytest.mark.parametrize("language,title,first", [
    ("en", "Customers", "Customer"), ("de", "Kunden", "Kunde"),
    ("fr", "Clients", "Client"), ("it", "Clienti", "Cliente"),
])
def test_empty_customer_workbook_has_localized_headers(application, language, title, first):
    client = register(application, language=language)
    response = client.get(EXPORT)
    assert response.status_code == 200
    assert response.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert response.headers["Content-Disposition"].startswith("attachment;")
    assert title.lower() + "-" in response.headers["Content-Disposition"]
    assert "no-store" in response.headers["Cache-Control"]
    sheet, cells, extent = extract(response.data)
    assert sheet == title and cells["A1"] == first and extent == "A1:K1"


def test_customer_export_preserves_text_and_isolates_workspaces(application):
    assert application.test_client().get(EXPORT).status_code == 302
    owner, other = register(application), register(application, "second")
    other.post("/api/customers", json={"name": "Separate workspace"})
    first = owner.post("/api/customers", json={"name": "Archived"}).json
    owner.delete(f'/api/customers/{first["id"]}')
    row = {
        "name": "=1+1", "contact": "@Name", "email": "hello@example.test", "phone": "+41 44 555 0199",
        "address": "Gartenstrasse 1\nHinterhaus", "postal_code": "00100", "city": "Zürich",
        "country": "CH", "tax_id": "000580", "terms": 14, "currency": "CHF",
    }
    assert owner.post("/api/customers", json=row).status_code == 201
    for role in ("owner", "editor", "viewer"):
        with application.app_context():
            member = Membership.query.order_by(Membership.user_id).first()
            member.role = role
            db.session.commit()
        assert EXPORT in owner.get("/customers").text
        response = owner.get(EXPORT + "?organization_id=2")
        assert response.status_code == 200
        _, cells, extent = extract(response.data)
        assert extent == "A1:K2"
        assert [cells[col + "2"] for col in "ABCDEFGHIJK"] == list(row.values())


def test_customer_archive_export_keeps_folder_and_workspace(application):
    client = register(application)
    stranger = register(application, "another")
    contact = client.post("/api/customers", json={"name": "Previous client"}).json
    client.post("/api/customers", json={"name": "Active client"})
    assert client.delete(f"/api/customers/{contact['id']}").status_code == 200
    assert client.get(EXPORT + "?filing=unknown").status_code == 422
    assert client.get(EXPORT + "?workspace=9999&filing=archived").status_code == 409
    archived = client.get(EXPORT + "?filing=archived")
    title, cells, extent = extract(archived.data)
    assert title == "Customers - Archive"
    assert extent == "A1:K2" and cells["A2"] == "Previous client"
    assert extract(client.get(EXPORT).data)[1]["A2"] == "Active client"
    assert "A2" not in extract(stranger.get(EXPORT + "?filing=archived").data)[1]


def test_mobile_customer_download(page, live_url):
    page.set_viewport_size({"width": 390, "height": 844})
    page.set_default_timeout(7000)
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/customers")
    assert page.locator(".topbar").evaluate("el => el.scrollWidth <= el.clientWidth")
    with page.expect_download() as pending:
        page.get_by_role("link", name="Export to Excel").click()
    download = pending.value
    assert download.suggested_filename.endswith(".xlsx")
    _, cells, extent = extract(download.path().read_bytes())
    assert "Nordlicht AG" in cells.values() and extent == "A1:K7"
