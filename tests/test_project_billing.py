"""A project name does not grant access or identify a saved customer."""
from datetime import date, timedelta

from playwright.sync_api import expect
import pytest

from test_management import workspace  # noqa: F401
from test_projects import PROJECTS, TIME, app, entry, login, project  # noqa: F401


def customer(client, *, city="Bonn"):
    response = client.post("/api/customers", json={
        "name": "Studio Nord", "email": city.lower() + "@example.test", "city": city,
        "country": "DE", "currency": "EUR", "terms": 14, "address": "Nordring 5",
    })
    assert response.status_code == 201
    return response.json


def billing(client):
    record = project(client, customer="Studio Nord")
    entry(client, record)
    hours = client.get(TIME, query_string={"project_id": record["id"]}).json
    return f"{PROJECTS}/{record['id']}/invoice", {
        "rate": "120", "tax": "0", "version": record["version"], "fingerprint": hours["fingerprint"],
    }


def test_project_invoice_customer_is_explicit_and_uses_directory_defaults(app):
    owner = login(app, "Owner")
    same_name = customer(owner, city="Berlin")
    selected = customer(owner)
    path, data = billing(owner)
    response = owner.post(path, json={**data, "customer": selected})
    assert response.status_code == 201
    invoice_id = response.json["id"]
    invoice = owner.get(f"/api/invoices/{invoice_id}").json
    assert invoice["customer"] == selected
    assert invoice["currency"] == "EUR" and invoice["totals"]["total"] == "180.00"
    assert date.fromisoformat(invoice["due_date"]) - date.fromisoformat(invoice["issue_date"]) == timedelta(days=14)
    assert owner.get("/api/invoices", query_string={"customer_id": selected["id"]}).json[0]["id"] == invoice_id
    assert owner.get("/api/invoices", query_string={"customer_id": same_name["id"]}).json == []
    assert owner.post(path, json={**data, "customer": selected}).status_code == 409
    assert owner.get(TIME).json["entries"][0]["invoice_id"] == invoice_id
    # Without a deliberate selection even an exact name match keeps the original free-text flow.
    path, data = billing(owner)
    fallback = owner.post(path, json=data)
    assert fallback.status_code == 201
    unlinked = owner.get(f"/api/invoices/{fallback.json['id']}").json
    assert unlinked["customer"]["name"] == selected["name"] and not unlinked["customer"].get("id")
    assert unlinked["currency"] == "CHF"


def test_unavailable_or_stale_customers_do_not_consume_numbers_or_lock_hours(app):
    owner = login(app, "Owner")
    contact = customer(owner)
    foreign = customer(login(app, "Other"))
    path, data = billing(owner)
    for role in ("Staff", "Viewer", "NoAccess"):
        assert login(app, role).post(path, json={**data, "customer": contact}).status_code == 403
    assert owner.post(path, json={**data, "customer": foreign}).status_code == 404
    assert owner.post(path, json={**data, "customer": {**contact, "terms": 999}}).status_code == 409
    record = f"/api/customers/{contact['id']}"
    updated = owner.put(record, json={"currency": "USD"}).json
    assert owner.post(path, json={**data, "customer": contact}).status_code == 409
    assert owner.delete(record).status_code == 200
    assert owner.post(path, json={**data, "customer": updated}).status_code == 404
    assert owner.get("/api/invoices").json == []
    assert owner.get("/api/profile").json["next_number"] == 1
    assert owner.get(TIME).json["available"] == 5400


@pytest.mark.parametrize("width", [320, 1366])
def test_saved_customer_picker_before_project_billing(workspace, live_url, width):
    page = workspace
    page.set_viewport_size({"width": width, "height": 780})
    page.goto(live_url + "/projects")
    ids = page.evaluate("""async () => {
        const project = await api('/api/projects', 'POST', {name:'Workshop', customer:'Studio Nord'})
        await api('/api/projects/time', 'POST', {project_id:project.id, seconds:5400, day:'2025-01-06'})
        await api('/api/customers', 'POST', {name:'Studio Nord', city:'Berlin'})
        const chosen = await api('/api/customers', 'POST', {
            name:'Studio Nord', email:'bonn@example.test', city:'Bonn', country:'DE', terms:14, currency:'EUR'
        })
        return {project:project.id, customer:chosen.id}
    }""")
    page.reload()
    page.locator('select[x-model="filter.project_id"]').select_option(str(ids["project"]))
    page.get_by_role("button", name="Create draft invoice").click()
    dialog = page.get_by_role("dialog")
    create = dialog.get_by_role("button", name="Create draft invoice")
    expect(dialog).to_contain_text("Name only")
    dialog.get_by_label("Hourly rate (CHF)").fill("140")
    dialog.get_by_role("button", name="Choose customer").click()
    expect(create).to_be_disabled()
    search = dialog.get_by_label("Search customers")
    expect(search).to_have_value("Studio Nord")
    expect(dialog.get_by_role("button", name="Studio Nord Berlin")).to_be_visible()
    search.fill("bonn@example.test")
    expect(dialog.get_by_role("button", name="Studio Nord Berlin")).to_have_count(0)
    dialog.get_by_role("button", name="Studio Nord bonn@example.test").click()
    expect(dialog).to_contain_text("EUR · 14 days")
    rate = dialog.get_by_label("Hourly rate (EUR)")
    expect(rate).to_have_value("")
    expect(rate).to_be_focused()
    rate.fill("120")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    create.click()
    page.wait_for_url("**/invoices/*/edit")
    invoice = page.request.get(page.url.replace("/invoices/", "/api/invoices/").removesuffix("/edit")).json()
    assert invoice["customer"]["id"] == ids["customer"]
    assert invoice["terms"] == 14 and invoice["currency"] == "EUR"
