"""Customer history, current balances and reversible directory changes."""
from datetime import timedelta
from io import BytesIO
import re

import pytest
from playwright.sync_api import expect
from pypdf import PdfReader

from app.extensions import db
from app.i18n import business_today
from app.models import AuditEvent, Membership
from test_backend import app, draft, issue, register  # noqa: F401
from test_management import workspace  # noqa: F401


def document(client, contact, kind="invoice", *, currency="CHF", due=2, price=72):
    row = draft(client, kind=kind)
    url = f"/api/invoices/{row['id']}"
    day = business_today() + timedelta(days=due)
    saved = client.put(url, json={
        "version": row["version"], "customer": contact, "currency": currency,
        "issue_date": (day - timedelta(days=30)).isoformat(), "due_date": day.isoformat(),
        "items": [{"name": "Service", "price": str(price), "quantity": "1"}],
    })
    assert saved.status_code == 200, saved.json
    issued = client.post(url + "/issue", json={"version": saved.json["version"]})
    assert issued.status_code == 200, issued.json
    return url, issued.json


def text(response):
    assert response.status_code == 200
    assert response.mimetype == "application/pdf" and response.cache_control.no_store
    pdf = PdfReader(BytesIO(response.data))
    assert all(abs(float(p.mediabox.width) - 595.28) < 1 for p in pdf.pages)
    return " ".join(p.extract_text() for p in pdf.pages)


def test_statement_current_customer_currency_overdue_fees_and_filing(app):
    client = register(app)
    contact = client.post("/api/customers", json={"name": "Sihl & Co", "email": "private@example.test"}).json
    assert client.put("/api/profile", json={"prefix": "WORK-", "quote_prefix": "QUO-"}).status_code == 200
    path = f"/customers/{contact['id']}/statement.pdf"
    assert client.get(path).status_code == 409
    url, overdue = document(client, contact, due=-1)
    reminder = client.post(url + "/reminders", json={
        "version": overdue["version"], "level": 1, "body": "Private text", "fee": "5.50"})
    assert reminder.status_code == 201
    part = client.post(url + "/payments", json={"amount": "10.00"}).json
    assert client.post(url + "/archive", json={"version": part["version"]}).status_code == 200
    _, current = document(client, contact, due=0, price=85)
    _, eur = document(client, contact, currency="EUR", price=123)
    paid_url, paid = document(client, contact)
    assert client.post(paid_url + "/payments", json={"amount": "72"}).status_code == 200
    trash_url, trashed = document(client, contact)
    assert client.delete(trash_url, json={"version": trashed["version"]}).status_code == 200
    void_url, void = document(client, contact)
    assert client.post(void_url + "/cancel", json={"reason": "Duplicate"}).status_code == 200
    _, quote = document(client, contact, "quote")
    _, other = document(client, {"name": "Another customer"})
    result = text(client.get(path + "?currency=CHF&lang=en"))
    assert all(value in result for value in (
        "Open invoices", "Sihl & Co", "152.50", "67.50", "5.50", overdue["number"], current["number"]))
    assert "Private text" not in result and "private@example.test" not in result
    assert all(row["number"] not in result for row in (eur, paid, trashed, void, quote, other))
    due = text(client.get(path + "?scope=overdue&lang=de"))
    assert "Überfällige Rechnungen" in due and current["number"] not in due and overdue["number"] in due
    french = text(client.get(path + "?currency=EUR&lang=fr"))
    assert "Factures ouvertes" in french and eur["number"] in french and overdue["number"] not in french
    assert "Fatture aperte" in text(client.get(path + "?lang=it"))
    for query in ("lang=xx", "scope=trash", "currency=XXX"):
        assert client.get(path + "?" + query).status_code == 422


def test_directory_restore_preserves_snapshots_products_and_original_links(app):
    client = register(app)
    url, invoice = issue(client)
    for resources, key in (("customers", invoice["customer"]["id"]), ("products", invoice["items"][0]["product_id"])):
        catalog = "/api/" + resources
        entry = catalog + "/" + str(key)
        before = client.get(entry).json
        assert client.delete(entry).status_code == 200
        assert client.get(catalog).json == []
        assert client.get(catalog + "?filing=archived").json == [before]
        assert client.put(entry, json={"name": "Out of date"}).status_code == 409
        assert client.post(entry + "/restore", json={}).status_code == 200
        assert client.post(entry + "/restore", json={}).status_code == 200
        assert client.get(catalog).json == [before]
        assert client.get(catalog + "?filing=archived").json == []
        with app.app_context():
            assert AuditEvent.query.filter_by(action=resources[:-1] + "_restored").count() == 1
    result = client.get(url).json
    for key in ("customer", "items", "version", "totals"):
        assert result[key] == invoice[key]


def test_workspace_and_module_limits_on_statement_and_restore(app):
    client = register(app)
    _, invoice = issue(client)
    cid = invoice["customer"]["id"]
    pid = invoice["items"][0]["product_id"]
    statement = f"/customers/{cid}/statement.pdf"
    other = register(app, "other@example.test")
    assert other.get(statement).status_code == 404
    assert client.get(statement + "?workspace=9999").status_code == 409
    restore = f"/api/customers/{cid}/restore"
    assert client.delete(f"/api/customers/{cid}").status_code == 200
    assert other.post(restore, json={}).status_code == 404

    def grant(role, *keys):
        with app.app_context():
            member = Membership.query.order_by(Membership.user_id).first()
            member.role, member.permissions = role, list(keys)
            db.session.commit()

    grant("editor", "customers", "quotes")
    assert client.get(statement).status_code == 403
    assert client.post(f"/api/products/{pid}/restore", json={}).status_code == 403
    assert b"statement.pdf" not in client.get(f"/customers/{cid}").data
    grant("editor", "invoices")
    assert client.get(statement).status_code == 403
    assert client.post(restore, json={}).status_code == 403
    assert client.get("/api/customers?filing=archived").status_code == 403
    grant("viewer")
    assert client.post(restore, json={}).status_code == 403
    assert "Open invoices" in text(client.get(statement))
    grant("editor", "customers", "invoices")
    assert client.post(restore, json={}).status_code == 200
    assert client.get(statement).status_code == 200


@pytest.mark.parametrize("width", [320, 1366])
def test_customer_history_statement_and_restore(workspace, live_url, width):
    page = workspace
    page.set_viewport_size({"width": width, "height": 830})
    page.goto(live_url + "/customers/4")
    page.get_by_role("button", name="Quotes 1").click()
    expect(page.locator("[x-ref=list] tbody")).to_contain_text("QUO-0001")
    page.reload()
    expect(page.get_by_role("link", name="QUO-0001", exact=True)).to_be_visible()
    page.locator("button.mg-stat.overdue").click()
    expect(page.locator(".mg-table-wrap").first).to_contain_text("INV-1042")
    expect(page.get_by_role("link", name="QUO-0001", exact=True)).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Statement PDF").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.locator('select[name="scope"]')).to_have_value("overdue")
    expect(dialog).to_contain_text("CHF")
    dialog.get_by_label("PDF language").select_option("it")
    with page.expect_download() as result:
        dialog.get_by_role("button", name="Download PDF").click()
    downloaded = PdfReader(result.value.path()).pages[0].extract_text()
    assert "Fatture scadute" in downloaded and "INV-1042" in downloaded
    dialog.get_by_role("button", name="Cancel").click()
    page.goto(live_url + "/customers")
    page.get_by_role("button", name="Archive Kern & Partner").click()
    dialog.get_by_role("button", name="Archive", exact=True).click()
    expect(page.get_by_role("link", name="Kern & Partner")).to_have_count(0)
    page.get_by_role("button", name="Archive", exact=True).click()
    expect(page.locator("[data-customer-export]")).to_have_attribute("href", re.compile("filing=archived"))
    page.get_by_role("link", name="Kern & Partner").click()
    expect(page.get_by_role("link", name="New quote", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Restore").click()
    expect(page.get_by_role("link", name="New quote", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Quotes 1")).to_be_visible()
