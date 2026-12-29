"""A customer response, delivery and billing are distinct parts of a quote's life."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from playwright.sync_api import expect
import pytest

from app.extensions import db
from app.i18n import business_today
from app.models import Membership
from test_backend import app, draft, register  # noqa: F401 - shared pytest fixture
from test_management import workspace  # noqa: F401 - shared pytest fixture


def issue_quote(c, *, expired=False):
    doc = draft(c, kind="quote")
    path = f"/api/invoices/{doc['id']}"
    dates = {}
    if expired:
        dates = {"issue_date": (business_today() - timedelta(days=5)).isoformat(),
                 "due_date": (business_today() - timedelta(days=1)).isoformat()}
    saved = c.put(path, json={
        "version": doc["version"], "customer": {"name": "Studio", "terms": 7},
        "items": [{"name": "Design", "price": "250", "quantity": "2", "tax": "8.1"}],
        "discount_type": "percent", "discount": "15", **dates,
    })
    assert saved.status_code == 200, saved.json
    result = c.post(path + "/issue", json={"version": saved.json["version"]})
    assert result.status_code == 200, result.json
    return path, result.json


def convert(c, path):
    return c.post(path + "/duplicate", json={"kind": "invoice"})


def test_customer_response_versioning_and_invoice_defaults(app):
    c = register(app)
    path, quote = issue_quote(c, expired=True)
    assert quote["quote_stage"] == "expired"
    endpoint = path + "/quote-decision"
    body = {"decision": "declined", "version": quote["version"]}
    assert c.post(endpoint, json={**body, "decision": "paid"}).status_code == 422
    declined = c.post(endpoint, json=body).json
    assert declined["quote_stage"] == "declined" and declined["delivery_status"] == "unsent"
    assert c.post(endpoint, json=body).status_code == 409
    assert convert(c, path).status_code == 409
    cleared = c.post(endpoint, json={"decision": "awaiting", "version": declined["version"]}).json
    assert cleared["quote_stage"] == "expired" and "quote_decision" not in cleared
    accepted = c.post(endpoint, json={"decision": "accepted", "version": cleared["version"]}).json
    assert accepted["quote_stage"] == "accepted"
    assert b'/quotes?status=accepted' in c.get("/dashboard").data
    assert c.put("/api/profile", json={"bank": "New bank", "payment_instructions": "Pay by transfer"}).status_code == 200
    invoice = convert(c, path).json
    assert b'/quotes?status=accepted' not in c.get("/dashboard").data
    assert invoice["items"] == quote["items"] and invoice["totals"] == quote["totals"]
    assert invoice["business"]["bank"] == "New bank" and invoice["payment_instructions"] == "Pay by transfer"
    assert invoice["terms"] == 7 and invoice["discount"] == quote["discount"]
    assert invoice["source_quote"]["id"] == quote["id"] and "quote_decision" not in invoice
    linked = c.get(path).json
    assert linked["business"] == quote["business"] and linked["quote_decision"] == "accepted"
    assert linked["linked_invoice"]["id"] == invoice["id"] and linked["quote_stage"] == "invoice_draft"
    assert c.get("/api/invoices?kind=quote").json[0]["linked_invoice"] == linked["linked_invoice"]
    compact, = c.get("/api/invoices?kind=quote&view=compact").json
    assert compact["customer"] == {"name": "Studio"} and "conditions" not in compact
    assert compact["quote_stage"] == "invoice_draft" and compact["linked_invoice"] == linked["linked_invoice"]
    copy = c.post(path + "/duplicate", json={}).json
    assert "linked_invoice" not in copy and "quote_decision" not in copy
    assert c.post(f"/api/invoices/{copy['id']}/quote-decision", json=body).status_code == 409


def test_concurrent_conversion_then_deletion_correction_and_cancellation(app):
    c = register(app)
    path, quote = issue_quote(c)
    cookie = c.get_cookie("session")

    def open_invoice(_):
        client = app.test_client()
        client.set_cookie("session", cookie.value)
        result = convert(client, path)
        assert result.status_code == 200
        return result.json

    with ThreadPoolExecutor(max_workers=3) as pool:
        docs = list(pool.map(open_invoice, range(5)))
    assert len({d["id"] for d in docs}) == 1 and len(c.get("/api/invoices").json) == 1
    assert c.get("/api/profile").json["next_number"] == 2
    first = docs[0]
    assert c.delete(f"/api/invoices/{first['id']}", json={"version": first["version"]}).json["filing"] == "deleted"
    invoice = convert(c, path).json
    assert invoice["id"] != first["id"]
    original = f"/api/invoices/{invoice['id']}"
    assert c.post(original + "/issue", json={"version": invoice["version"]}).status_code == 200
    assert c.get(path).json["quote_stage"] == "invoiced"
    revision = c.post(original + "/revise", json={"reason": "Corrected description"}).json
    assert convert(c, path).json["id"] == invoice["id"]
    corrected = f"/api/invoices/{revision['id']}"
    issued = c.post(corrected + "/issue", json={"version": revision["version"]}).json
    assert convert(c, path).json["id"] == issued["id"]
    archived = c.post(corrected + "/archive", json={"version": issued["version"]}).json
    assert archived["filing"] == "archived" and convert(c, path).json["filing"] == "archived"
    assert c.post(corrected + "/cancel", json={"reason": "Reissue"}).status_code == 200
    assert c.get(path).json["quote_stage"] == "awaiting"
    assert convert(c, path).json["id"] != issued["id"]


def test_conversion_scoped_and_links_respect_module_grants(app):
    c = register(app)
    path, quote = issue_quote(c)
    invoice = convert(c, path).json
    other = register(app, "other@example.test")
    assert other.get(path).status_code == convert(other, path).status_code == 404
    assert other.post(path + "/quote-decision", json={"decision": "accepted", "version": quote["version"]}).status_code == 404
    assert c.post("/api/invoices", json={"client_id": "quote:1234567"}).status_code == 422

    def grant(role, *keys):
        with app.app_context():
            member = Membership.query.order_by(Membership.user_id).first()
            member.role, member.permissions = role, list(keys)
            db.session.commit()

    grant("editor", "quotes")
    assert "linked_invoice" not in c.get(path).json
    assert "linked_invoice" not in c.get("/api/invoices?kind=quote").json[0]
    assert convert(c, path).status_code == 403
    grant("editor", "invoices")
    assert "source_quote" not in c.get(f"/api/invoices/{invoice['id']}").json
    assert convert(c, path).status_code == 403
    grant("editor", "quotes", "invoices")
    assert convert(c, path).json["id"] == invoice["id"]
    grant("viewer")
    assert c.post(path + "/quote-decision", json={"decision": "accepted", "version": quote["version"]}).status_code == 403
    assert convert(c, path).status_code == 403


@pytest.mark.parametrize("width", [360, 1366])
def test_quote_browser(workspace, live_url, width):
    page = workspace
    page.set_viewport_size({"width": width, "height": 820})
    page.goto(live_url + "/quotes")
    quote_link = page.get_by_role("link", name="QUO-0001", exact=True)
    quote_link.click()
    response = page.get_by_label("Customer response")
    expect(response).to_be_in_viewport()
    response.select_option("declined")
    expect(page.locator(".mg-status")).to_have_text("Declined")
    create = page.get_by_role("button", name="Create invoice")
    expect(create).to_be_hidden()
    response.select_option("accepted")
    expect(create).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(live_url + "/quotes?status=accepted")
    expect(page.get_by_label("Filter by status")).to_have_value("accepted")
    quote_link.click()
    expect(response).to_have_value("accepted")
    expect(page.get_by_role("link", name="Back to results")).to_have_attribute("href", "/quotes?status=accepted")
    create.click()
    page.wait_for_url("**/invoices/*/edit")
    edit_url = page.url
    page.goto(live_url + "/quotes?status=invoice_draft")
    expect(page.locator(".mg-badge")).to_contain_text("Invoice draft")
    quote_link.click()
    expect(create).to_be_hidden()
    expect(page.get_by_role("link", name="Invoice INV-")).to_have_attribute("href", edit_url.removeprefix(live_url))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
