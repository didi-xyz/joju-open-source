"""Isolated SQLite tests, or TEST_DATABASE_URL pointing to a PostgreSQL test DB."""

from joju_mailbox import verified_post
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import create_engine, event
from sqlalchemy.schema import CreateSchema, DropSchema

from app import create_app
from app.extensions import db
from app.models import Membership, PublicLink, User, utcnow


@pytest.fixture
def app(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    options = {}
    admin = None
    if url:
        assert url.startswith("postgresql+psycopg://")
        schema = "joju_test_" + uuid4().hex
        admin = create_engine(url)
        with admin.begin() as conn:
            conn.execute(CreateSchema(schema))
        options = {"connect_args": {"options": f"-csearch_path={schema}"}}
    app = create_app({
        "TESTING": True, "DEMO_MODE": False, "RATELIMIT_ENABLED": False,
        "WTF_CSRF_ENABLED": False, "SMTP_HOST": None, "SMTP_FROM": None,
        "SQLALCHEMY_DATABASE_URI": url or f"sqlite:///{tmp_path / 'test.db'}",
        "SQLALCHEMY_ENGINE_OPTIONS": options,
    })
    try:
        with app.app_context():
            db.create_all()
        yield app
    finally:
        with app.app_context():
            db.engine.dispose()
        if admin:
            with admin.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
            admin.dispose()


def register(app, address="owner@work.test"):
    client = app.test_client()
    response = verified_post(client, "/register", data={
        "name": "Alex", "company": "Examples", "email": address, "password": "testing-pass",
    })
    assert response.status_code == 302
    return client


def draft(c, key=None, kind="invoice"):
    response = c.post("/api/invoices", json={"client_id": key or uuid4().hex, "kind": kind})
    assert response.status_code in (200, 201)
    return response.json


def issue(c):
    customer = c.post("/api/customers", json={"name": "Alex’s AG", "email": "alex@example.test"}).json
    product = c.post("/api/products", json={"name": "Editing", "price": "100", "tax": "8.1"}).json
    doc = draft(c)
    url = f'/api/invoices/{doc["id"]}'
    saved = c.put(url, json={
        "version": doc["version"], "customer": customer,
        "items": [{**product, "product_id": product["id"]}], "totals": {"total": "1"},
    })
    assert saved.status_code == 200
    assert saved.json["totals"]["total"] == "108.10"
    response = c.post(url + "/issue", json={"version": saved.json["version"]})
    assert response.status_code == 200
    assert response.json["status"] == "issued"
    return url, response.json


def test_autosave_skips_unchanged_item_writes_and_preserves_versions(app):
    c = register(app)
    original = draft(c)
    path = f'/api/invoices/{original["id"]}'
    lines = [{"name": f"Service {n}", "quantity": "2", "price": "40", "discount": "15"}
             for n in range(30)]
    start = c.put(path, json={"version": original["version"], "items": lines}).json
    headers = {"X-Joju-Autosave": "1"}
    commands = []

    def track(conn, cursor, statement, *args):
        commands.append(statement.lstrip().lower())

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", track)
    try:
        saved = c.put(path, headers=headers, json={"version": start["version"], "notes": "Changed"})
    finally:
        event.remove(engine, "before_cursor_execute", track)
    assert set(saved.json) == {"version", "totals"}
    assert saved.json["totals"] == start["totals"]
    assert saved.json["version"] > start["version"]
    assert not any("invoice_items" in s and s.startswith(("insert", "delete", "update")) for s in commands)
    assert not any("invoice_revisions" in s or "public_links" in s or "audit_events" in s for s in commands)
    assert c.put(path, headers=headers, json={"version": start["version"], "items": []}).status_code == 409
    reduced = c.put(path, headers=headers, json={"version": saved.json["version"], "items": [lines[2], lines[0]]})
    after = c.get(path).json
    assert reduced.json["totals"] == after["totals"]
    assert after["notes"] == "Changed" and [i["name"] for i in after["items"]] == ["Service 2", "Service 0"]
    cleared = c.put(path, headers=headers, json={"version": after["version"], "items": []})
    assert cleared.json["totals"]["total"] == "0.00" and c.get(path).json["items"] == []


def test_authentication_and_csrf(app):
    client = register(app)
    with app.app_context():
        user = User.query.one()
        assert user.password_hash != "testing-pass" and user.check_password("testing-pass")
    client.post("/logout")
    assert client.get("/api/profile").status_code == 401
    assert client.get("/invoices/new").status_code == 302
    assert client.post("/login", data={"email": "owner@work.test", "password": "bad"}).status_code == 401
    app.config["WTF_CSRF_ENABLED"] = True
    body = {"email": "owner@work.test", "password": "testing-pass"}
    assert client.post("/login", data=body).status_code == 400
    page = client.get("/login")
    body["csrf_token"] = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode()
    assert client.post("/login", data=body).status_code == 302
    assert client.post("/api/customers", json={"name": "No token"}).status_code == 400


def test_autosave_recovery_conflict_and_idempotency(app):
    c = register(app)
    key = uuid4().hex
    first = draft(c, key)
    assert draft(c, key)["id"] == first["id"]
    url = f'/api/invoices/{first["id"]}'
    assert c.post(url + "/issue", json={"version": first["version"]}).status_code == 422
    saved = c.put(url, json={"version": first["version"], "notes": "Incomplete", "items": [{}]})
    assert saved.status_code == 200
    assert saved.json["version"] > first["version"]
    assert c.put(url, json=first).status_code == 409
    c.post("/logout")
    c.post("/login", data={"email": "owner@work.test", "password": "testing-pass"})
    assert c.get(url).json["notes"] == "Incomplete"
    assert len(c.get("/api/invoices").json) == 1


def test_independent_number_series_and_optional_prefixes(app):
    owner = register(app)
    assert draft(owner)["number"] == draft(owner, kind="quote")["number"] == "0001"
    assert owner.put("/api/profile", json={"prefix": "RE-", "quote_prefix": "OF_"}).status_code == 200
    assert draft(owner, kind="quote")["number"] == "OF_0002"
    assert draft(owner)["number"] == "RE-0002"
    for bad in ("A B", "../", "a" * 25):
        assert owner.put("/api/profile", json={"quote_prefix": bad}).status_code == 422
    assert owner.put("/api/profile", json={"prefix": "", "quote_prefix": ""}).status_code == 200
    assert draft(owner)["number"] == draft(owner, kind="quote")["number"] == "0003"
    assert [row["number"] for row in owner.get("/api/invoices").json] == ["0003", "RE-0002", "0001"]


def test_default_tax_inheritance_overrides_and_immutable_line_rates(app):
    owner = register(app)
    product = owner.post("/api/products", json={"name": "Service"}).json
    assert product["inherit_tax"] and product["tax"] == "0"
    path = "/api/products/" + str(product["id"])
    standard = owner.post("/api/tax-rates", json={"name": "Standard", "rate": "8.1"}).json
    reduced = owner.post("/api/tax-rates", json={"name": "Reduced", "rate": "2.6"}).json
    assert standard["is_default"] and not reduced["is_default"]
    assert owner.get(path).json["tax"] == "8.1"
    assert owner.put(path, json={"unit": "h"}).json["inherit_tax"]
    exempt = owner.post("/api/products", json={"name": "Exempt", "tax": "0"}).json
    assert not exempt["inherit_tax"] and exempt["tax"] == "0"
    other = register(app, "second@work.test")
    assert other.put("/api/tax-rates", json={"default_id": standard["id"]}).status_code == 404
    assert other.get("/api/tax-rates").json == []
    assert other.post("/api/products", json={"name": "Other"}).json["tax"] == "0"
    doc = draft(owner, kind="quote")
    url = f'/api/invoices/{doc["id"]}'
    response = owner.put(url, json={"version": doc["version"], "items": [
        {"name": "Work", "price": "100"}, {"name": "Manual exemption", "price": "100", "tax": "0"},
        {"name": "Service", "price": "100", "product_id": product["id"]},
        {"name": "Exempt", "price": "100", "product_id": exempt["id"]},
    ]})
    assert response.json["totals"]["tax"] == "16.20"
    assert [item["tax"] for item in response.json["items"]] == ["8.1", "0", "8.1", "0"]
    assert owner.put("/api/tax-rates", json={"default_id": reduced["id"]}).status_code == 200
    assert owner.get(path).json["tax"] == "2.6"
    assert owner.put(path, json={"tax": "0"}).json["tax"] == "0"
    assert owner.put(path, json={"tax": None}).json["tax"] == "2.6"
    assert owner.put("/api/tax-rates", json={"default_id": None}).status_code == 200
    assert owner.get(path).json["tax"] == "0"
    assert owner.put("/api/tax-rates", json={"default_id": standard["id"]}).status_code == 200
    assert owner.delete("/api/tax-rates/" + str(standard["id"])).status_code == 200
    assert owner.get(path).json["tax"] == "0"
    assert owner.get(url).json["totals"]["tax"] == "16.20"


def test_head_requests_do_not_mutate_catalog_or_invoices(app):
    owner = register(app)
    product = owner.post("/api/products", json={"name": "Original"}).json
    path = f'/api/products/{product["id"]}'
    assert owner.head(path, json={"name": "Changed", "tax": "5"}).status_code == 200
    assert owner.get(path).json["name"] == "Original"
    assert owner.head("/api/tax-rates", json={"name": "Unexpected", "rate": "5"}).status_code == 200
    assert owner.get("/api/tax-rates").json == []
    doc = draft(owner)
    path = f'/api/invoices/{doc["id"]}'
    assert owner.head(path, json={"version": doc["version"], "notes": "Change"}).status_code == 200
    assert owner.get(path).json["version"] == doc["version"]


def test_concurrent_numbers_and_retried_creation(app):
    c = register(app)
    with c.session_transaction() as session:
        auth = dict(session)

    def create(key):
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(auth)
        return draft(client, key)["number"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        numbers = list(pool.map(create, [uuid4().hex for _ in range(12)]))
        retried = list(pool.map(create, [uuid4().hex] * 6))
    assert len(set(numbers)) == 12
    assert len(set(retried)) == 1
    assert len(c.get("/api/invoices").json) == 13


def test_tenant_isolation_and_roles(app):
    a = register(app)
    url, doc = issue(a)
    b = register(app, "owner@another.test")
    for path in [url, f'/invoices/{doc["id"]}/pdf', f'/api/customers/{doc["customer"]["id"]}',
                 f'/api/products/{doc["items"][0]["product_id"]}']:
        assert b.get(path).status_code == 404
    assert b.get("/api/invoices").json == []
    assert b.post(url + "/duplicate").status_code == 404
    assert b.post("/api/preview", json=doc).status_code == 404
    own = draft(b)
    own_url = f'/api/invoices/{own["id"]}'
    for key in ("customer", "items"):
        assert b.put(own_url, json={"version": own["version"], key: doc[key]}).status_code == 404
    with app.app_context():
        Membership.query.update({"role": "viewer"})
        db.session.commit()
    assert a.get(url).status_code == 200
    assert a.post(url + "/duplicate").status_code == 403
    assert a.put("/api/profile", json={"name": "No permission"}).status_code == 403


def test_snapshots_revision_duplicate_and_payments(app):
    c = register(app)
    url, doc = issue(c)
    assert c.put(url, json={**doc, "items": []}).status_code == 409
    c.put("/api/profile", json={"name": "Updated", "branding": {"accent": "#211445"}})
    c.put(f'/api/customers/{doc["customer"]["id"]}', json={"name": "Updated"})
    c.put(f'/api/products/{doc["items"][0]["product_id"]}', json={"price": "8"})
    assert c.get(url).json == doc
    duplicate = c.post(url + "/duplicate", json={}).json
    assert duplicate["number"] != doc["number"] and duplicate["items"] == doc["items"]
    correction = c.post(url + "/revise", json={"reason": "Adjusted scope"}).json
    replacement = f'/api/invoices/{correction["id"]}'
    assert c.get(url).json["status"] == "issued"
    assert c.post(replacement + "/issue", json={"version": correction["version"]}).status_code == 200
    assert c.get(url).json["status"] == "cancelled"
    payment_url = replacement + "/payments"
    first = c.post(payment_url, json={"amount": "8.10"}).json
    assert first["status"] == "partial"
    assert first["totals"]["balance"] == "100.00"
    assert c.post(payment_url, json={"amount": "101"}).status_code == 422
    assert c.post(payment_url, json={"amount": "100"}).json["status"] == "paid"
    assert c.post(replacement + "/cancel", json={"reason": "No"}).status_code == 409
    assert len(c.get(f'/api/payments?customer_id={doc["customer"]["id"]}').json) == 2


def test_link_revocation_expiry_and_removed_smtp_route(app, monkeypatch):
    c = register(app)
    url, doc = issue(c)
    public = app.test_client()
    assert c.post(url + "/send", json={"email": "pay@example.test"}).status_code == 404
    assert c.get(url).json["delivery_status"] == "unsent"
    monkeypatch.setattr("app.rendering.render_pdf", lambda data: b"%PDF-test")
    path = urlsplit(c.post(url + "/share").json["url"]).path
    assert public.get(path).status_code == 200
    assert c.get(url).json["delivery_status"] == "viewed"
    assert c.delete(url + "/share").status_code == 200
    assert public.get(path).status_code == 404
    path = urlsplit(c.post(url + "/share").json["url"]).path
    with app.app_context():
        PublicLink.query.update({"expires_at": utcnow() - timedelta(seconds=1)})
        db.session.commit()
    assert public.get(path).status_code == 404


def test_upload_validation_tenant_and_preview_escaping(app):
    c = register(app)
    stream = BytesIO()
    Image.new("RGB", (16, 16)).save(stream, "PNG")
    png = stream.getvalue()
    assert c.post("/api/logo", data={"file": (BytesIO(b"<svg/>"), "test.png")}).status_code == 422
    logo = c.post("/api/logo", data={"file": (BytesIO(png), "photo.png")}).json["url"]
    assert c.get(logo).mimetype == "image/png"
    other = register(app, "other@another.test")
    assert other.get(logo).status_code == 404
    assert other.put("/api/profile", json={"logo": logo}).status_code == 422
    assert c.put("/api/profile", json={"logo": "file:///private"}).status_code == 422
    doc = draft(c)
    url = f'/api/invoices/{doc["id"]}/attachments'
    updated = c.post(url, data={"file": (BytesIO(png), "test.png")}).json
    attachment = updated["attachments"][0]
    assert c.get(attachment["url"]).status_code == 200
    assert other.get(attachment["url"]).status_code == 404
    assert c.delete(f'{url}/{attachment["id"]}').json["attachments"] == []
    preview = c.post("/api/preview", json={**doc, "notes": "<script>untrusted</script>"})
    assert "&lt;script&gt;" in preview.json["html"]
    assert "<script>" not in preview.json["html"]
