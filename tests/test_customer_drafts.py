"""Starting a document from a saved customer's details without retyping."""
from datetime import date
import json
import re

from playwright.sync_api import expect
import pytest

from app.extensions import db
from app.models import Membership
from test_backend import app, register  # noqa: F401
from test_management import workspace  # noqa: F401


def customer(client, name="Lugano Studio", terms=14):
    return client.post("/api/customers", json={
        "name": name, "terms": terms, "currency": "EUR", "address": "Via Lago 1",
        "postal_code": "6900", "city": "Lugano", "contact": "Alex", "email": "alex@example.test",
    }).json


@pytest.mark.parametrize("kind, terms, expected", [("invoice", 14, 14), ("invoice", 0, 0), ("quote", 14, 41)])
def test_customer_prefill_is_one_atomic_snapshot(app, kind, terms, expected):
    client = register(app)
    assert client.put("/api/profile", json={"quote_terms": 41}).status_code == 200
    saved = customer(client, terms=terms)
    path = f"/{kind}s/new?customer_id={saved['id']}"
    preview = client.get(path)
    assert preview.status_code == 200
    boot = json.loads(re.search(r'id="editor-data">(.+?)</script>', preview.text)[1])
    assert boot["customer_id"] == saved["id"]
    assert client.get("/api/invoices?kind=" + kind).json == []
    request = {"kind": kind, "client_id": boot["client"], "customer_id": saved["id"]}
    response = client.post("/api/invoices", json=request)
    assert response.status_code == 201
    doc = response.json
    assert doc["state"] == "draft" and doc["kind"] == kind and doc["number"] == "0001"
    assert doc["customer"] == saved and doc["currency"] == "EUR"
    assert doc["terms"] == expected
    assert (date.fromisoformat(doc["due_date"]) - date.fromisoformat(doc["issue_date"])).days == expected
    assert client.put(f"/api/customers/{saved['id']}", json={"name": "Updated"}).status_code == 200
    retry = client.post("/api/invoices", json=request)
    assert retry.status_code == 200 and retry.json["id"] == doc["id"]
    assert retry.json["customer"] == saved and retry.json["version"] == doc["version"]
    other = customer(client, name="Another customer")
    assert client.post("/api/invoices", json={**request, "customer_id": other["id"]}).status_code == 409
    assert len(client.get("/api/invoices?kind=" + kind).json) == 1


def test_customer_shortcut_is_scoped_and_rechecked_on_post(app):
    client = register(app)
    other = register(app, "other@work.test")
    saved = customer(client)
    uid = saved["id"]
    path = f"/invoices/new?customer_id={uid}"
    request = {"client_id": "draft-from-customer", "customer_id": uid}
    assert other.get(path).status_code == 404
    assert other.post("/api/invoices", json=request).status_code == 404
    assert client.get(path + "&workspace=999").status_code == 409
    assert client.get(path).status_code == 200
    assert client.delete(f"/api/customers/{uid}").status_code == 200
    assert path not in client.get(f"/customers/{uid}").text
    assert client.get(path).status_code == 404
    assert client.post("/api/invoices", json=request).status_code == 404
    assert client.post("/api/invoices", json={**request, "customer_id": None}).status_code == 422
    assert client.get("/api/invoices").json == []


@pytest.mark.parametrize("role, permissions", [
    ("viewer", None), ("editor", ["customers"]), ("editor", ["invoices"]),
    ("editor", ["quotes", "customers"]), ("editor", ["invoices", "customers"]),
])
def test_customer_shortcut_requires_directory_and_document_permissions(app, role, permissions):
    client = register(app)
    uid = customer(client)["id"]
    with app.app_context():
        member = Membership.query.one()
        member.role, member.permissions = role, permissions
        db.session.commit()
    detail = client.get(f"/customers/{uid}")
    for kind in ("invoice", "quote"):
        allowed = role == "editor" and "customers" in permissions and kind + "s" in permissions
        path = f"/{kind}s/new?customer_id={uid}"
        assert (path in detail.text) == allowed
        assert client.get(path).status_code == (200 if allowed else 403)
        payload = {"kind": kind, "client_id": f"new-{kind}", "customer_id": uid}
        assert client.post("/api/invoices", json=payload).status_code == (201 if allowed else 403)


@pytest.mark.parametrize("width, kind", [(360, "invoice"), (1280, "quote")])
def test_customer_to_editor(workspace, live_url, width, kind):
    page = workspace
    page.set_viewport_size({"width": width, "height": 780})
    page.goto(live_url + "/customers/1")
    name = page.locator(".mg h1").inner_text()
    for label in ("New invoice", "New quote"):
        expect(page.get_by_role("link", name=label, exact=True)).to_be_visible()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    with page.expect_response(lambda r: r.url == live_url + "/api/invoices" and r.request.method == "POST") as req:
        page.get_by_role("link", name="New " + kind, exact=True).click()
    draft = req.value.json()
    assert draft["kind"] == kind and draft["customer"]["id"] == 1
    expect(page).to_have_url(live_url + f"/invoices/{draft['id']}/edit")
    expect(page.locator(".customer-main")).to_contain_text(name)
    page.reload()
    expect(page.locator(".customer-main")).to_contain_text(name)
    assert page.request.get(live_url + f"/api/invoices/{draft['id']}").json()["version"] == draft["version"]
