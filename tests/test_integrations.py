"""API authentication, permissions and real invoice generation in isolated workspaces."""

from joju_mailbox import verified_post
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO

from playwright.sync_api import expect
from pypdf import PdfReader
import pytest

from app import create_app
from app.extensions import db
from app.integrations import ApiInvoice, ApiKey
from app.models import AuditEvent, Invoice, Membership
from test_rendering import scan_qr

KEYS = "/api/settings/keys"
INVOICES = "/api/v1/invoices"
BODY = {
    "customer": {"name": "Alpine AG", "email": "office@alpine.test"},
    "items": [{"name": "Design", "quantity": "2", "price": "120.00", "tax": "8.1"}],
    "issue_date": "2026-01-03", "terms": 15, "currency": "CHF",
}


@pytest.fixture
def application(tmp_path):
    app = create_app({
        "TESTING": True, "RATELIMIT_ENABLED": False, "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "isolated-key-tests", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'api.db'}",
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def register(app, name="studio"):
    client = app.test_client()
    result = verified_post(client, "/register", data={"name": name, "company": name, "email": f"{name}@example.test",
                                           "password": "test-secret-2026"})
    assert result.status_code == 302
    return client


def new_key(owner, can_issue=False):
    response = owner.post(KEYS, json={"name": "Order sync", "can_issue": can_issue})
    assert response.status_code == 201
    return response.json["secret"], response.json["key"]["id"]


def headers(secret, order="order-17"):
    return {"Authorization": "Bearer " + secret, "Idempotency-Key": order}


def test_payment_reference_is_read_only_and_frozen_when_issued(application):
    owner = register(application)
    address = {"address": "Uferstrasse 8", "postal_code": "3011", "city": "Bern", "country": "CH"}
    assert owner.put("/api/profile", json={
        **address, "iban": "CH93 0076 2011 6238 5295 7", "branding": {"swiss_qr": True},
    }).status_code == 200
    secret, _ = new_key(owner, True)
    c = application.test_client()
    body = {**BODY, "customer": {**BODY["customer"], **address}, "issue": True, "reference": "PO-84"}
    auth = headers(secret)
    assert c.post(INVOICES, headers=auth, json={**body, "payment_reference": "fake"}).status_code == 422
    response = c.post(INVOICES, headers=auth, json=body)
    assert response.status_code == 201 and response.json["reference"] == "PO-84"
    ref = response.json["payment_reference"]
    assert ref == {"number": "0001", "type": "SCOR", "value": "RF740001", "display": "RF74 0001"}
    assert owner.put("/api/profile", json={"country": "DE"}).status_code == 200
    assert c.post(INVOICES, headers=auth, json=body).json["payment_reference"] == ref
    url = response.headers["Location"]
    assert c.get(url, headers=auth).json["payment_reference"] == ref
    # Before the change the customer's address was printed and encoded. A
    # re-download must reproduce the issued document with either reference type.
    with application.app_context():
        invoice = db.session.get(Invoice, response.json["id"])
        invoice.options = {k: v for k, v in invoice.options.items() if k != "open_qr_payer"}
        db.session.commit()
    original = c.get(response.json["pdf_url"], headers=auth)
    lines = scan_qr(original.data)
    assert lines[20:27] == ["S", "Alpine AG", "Uferstrasse", "8", "3011", "Bern", "CH"]
    assert lines[27:29] == ["SCOR", ref["value"]]
    assert PdfReader(BytesIO(original.data)).pages[-1].extract_text().count("Alpine AG") == 3
    with application.app_context():
        invoice = db.session.get(Invoice, response.json["id"])
        invoice.options = {k: v for k, v in invoice.options.items() if k != "payment_reference"}
        db.session.commit()
    assert c.get(url, headers=auth).json["payment_reference"] is None
    pdf = c.get(response.json["pdf_url"], headers=auth)
    assert scan_qr(pdf.data)[20:27] == lines[20:27]
    text = PdfReader(BytesIO(pdf.data)).pages[-1].extract_text()
    assert "0001" in text and "RF74" not in text and "Payment reference" not in text


def test_api_issues_qr_invoice_with_only_customer_name(application):
    owner = register(application)
    assert owner.put("/api/profile", json={
        "address": "Uferstrasse 8", "postal_code": "3011", "city": "Bern", "country": "CH",
        "iban": "CH93 0076 2011 6238 5295 7", "branding": {"swiss_qr": True},
    }).status_code == 200
    auth = headers(new_key(owner, True)[0])
    c = application.test_client()
    result = c.post(INVOICES, headers=auth, json={**BODY, "customer": {"name": "Alpine AG"}, "issue": True})
    assert result.status_code == 201, result.text
    pdf = c.get(result.json["pdf_url"], headers=auth)
    assert scan_qr(pdf.data)[20:27] == [""] * 7
    assert PdfReader(BytesIO(pdf.data)).pages[-1].extract_text().count("Alpine AG") == 1


def test_owner_key_management_guarded_by_role_session_and_csrf(application):
    owner = register(application)
    outsider = register(application, "other")
    secret, key_id = new_key(owner)
    assert secret not in owner.get(KEYS).text
    assert secret not in owner.get("/settings/api").text
    assert outsider.get(KEYS).json == []
    assert outsider.delete(f"{KEYS}/{key_id}").status_code == 404
    assert application.test_client().get(KEYS, headers=headers(secret)).status_code == 401
    with application.app_context():
        key = db.session.get(ApiKey, key_id)
        assert key.token_hash == sha256(secret.encode()).hexdigest()
        assert key.prefix != secret and secret.startswith(key.prefix)
        assert all(secret not in str(event.details) for event in AuditEvent.query)
    application.config["WTF_CSRF_ENABLED"] = True
    assert owner.post(KEYS, json={"name": "Without CSRF"}).status_code == 400
    assert owner.delete(f"{KEYS}/{key_id}").status_code == 400
    anon = application.test_client()
    assert anon.post(INVOICES, json=BODY, headers=headers(secret)).status_code == 201
    assert anon.get("/api/profile").status_code == 401
    application.config["WTF_CSRF_ENABLED"] = False
    with application.app_context():
        Membership.query.update({"role": "editor"})
        db.session.commit()
    assert owner.get("/settings/api").status_code == 403
    assert owner.post(KEYS, json={"name": "Forbidden"}).status_code == 403
    assert owner.delete(f"{KEYS}/{key_id}").status_code == 403
    assert anon.post(INVOICES, json=BODY, headers=headers(secret)).status_code == 401


def test_bearer_scope_is_independent_of_cookies_and_other_keys(application):
    a = register(application)
    b = register(application, "other")
    secret, key_id = new_key(a)
    other, _ = new_key(a)
    unrelated, _ = new_key(b)
    web = a.post("/api/invoices", json={"client_id": "manual-draft"}).json
    assert b.post(INVOICES, json=BODY).status_code == 401
    assert b.post(INVOICES, json=BODY, headers=headers("invalid")).status_code == 401
    # An unrelated signed-in user's cookie must never change the key's organization.
    response = b.post(INVOICES, json=BODY, headers=headers(secret))
    assert response.status_code == 201
    doc = response.json
    assert doc["totals"]["total"] == "259.44" and doc["state"] == "draft"
    assert doc["payment_reference"] == {"number": doc["number"], "type": "NON", "value": "", "display": ""}
    assert doc["due_date"] == "2026-01-18"
    assert {"business", "payments", "history", "attachments", "branding"}.isdisjoint(doc)
    assert b.get("/api/profile").json["name"] == "other"
    assert b.get("/api/invoices").json == []
    assert len(a.get("/api/invoices").json) == 2
    assert a.get(KEYS).json[-1]["last_used_at"]
    url = response.headers["Location"]
    assert b.get(url, headers=headers(secret)).json == doc
    for path in [url, doc["pdf_url"]]:
        assert a.get(path).status_code == 401
        assert a.get(path, headers=headers(other)).status_code == 404
        assert b.get(path, headers=headers(unrelated)).status_code == 404
    assert a.get(f'{INVOICES}/{web["id"]}', headers=headers(secret)).status_code == 404
    with application.app_context():
        event = AuditEvent.query.filter_by(invoice_id=doc["id"], action="created").one()
        assert event.actor_id is None and event.details["api_key_id"] == key_id
    assert a.delete(f"{KEYS}/{key_id}").json["revoked_at"]
    assert a.get(url, headers=headers(secret)).status_code == 401
    assert a.post(INVOICES, json=BODY, headers=headers(secret)).status_code == 401
    assert a.get(f'/api/invoices/{doc["id"]}').status_code == 200


def test_api_uses_company_tax_unless_a_line_overrides_it(application):
    owner = register(application)
    owner.post("/api/tax-rates", json={"name": "VAT", "rate": "8.1"})
    key, _ = new_key(owner)
    payload = {**BODY, "items": [{"name": "Standard", "price": "100"},
                                 {"name": "Exempt", "price": "100", "tax": "0"}]}
    response = application.test_client().post(INVOICES, json=payload, headers=headers(key))
    assert response.status_code == 201
    assert response.json["totals"]["total"] == "208.10"


def test_transactional_issue_and_pdf(application):
    owner = register(application)
    draft_key, _ = new_key(owner)
    issue_key, _ = new_key(owner, can_issue=True)
    client = application.test_client()
    request = {**BODY, "issue": True}
    assert client.post(INVOICES, json=request, headers=headers(draft_key)).status_code == 403
    invalid = {**request, "discount_type": "fixed", "discount": "241"}
    assert client.post(INVOICES, json=invalid, headers=headers(issue_key)).status_code == 422
    assert owner.get("/api/invoices").json == []
    response = client.post(INVOICES, json=request, headers=headers(issue_key))
    assert response.status_code == 201
    doc = response.json
    assert doc["state"] == "issued" and doc["number"] == "0001"
    pdf = client.get(doc["pdf_url"], headers=headers(issue_key))
    assert pdf.status_code == 200 and pdf.mimetype == "application/pdf"
    content = PdfReader(BytesIO(pdf.data)).pages[0].extract_text()
    assert doc["number"] in content and BODY["customer"]["name"] in content
    conflict = client.post(INVOICES, json={**request, "reference": "correction"}, headers=headers(issue_key))
    assert conflict.status_code == 409
    assert len(owner.get("/api/invoices").json) == 1


def test_parallel_retry_returns_one_draft(application):
    owner = register(application)
    secret, _ = new_key(owner)

    def create(_):
        return application.test_client().post(INVOICES, json=BODY, headers=headers(secret))

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(create, range(5)))
    assert sorted(r.status_code for r in results) == [200, 200, 200, 200, 201]
    assert len({r.json["id"] for r in results}) == 1
    with application.app_context():
        assert Invoice.query.count() == ApiInvoice.query.count() == 1


def test_strict_input_and_idempotency(application):
    owner = register(application)
    secret, _ = new_key(owner)
    client = application.test_client()
    assert client.post(INVOICES, json=BODY, headers=headers(secret, "")).status_code == 422
    for change in [
        {"items": []}, {"items": [{"name": "Missing price"}]},
        {"items": [{"name": "Price", "price": 2.125}]}, {"items": [{"price": "1", "product_id": 1}]},
        {"currency": "ABCD"}, {"customer": {"name": "A", "id": 12}}, {"customer": {"email": "bad"}},
        {"business": {"name": "Override"}}, {"organization_id": 1}, {"number": "Fake"},
        {"totals": {"total": "1.00"}}, {"due_date": "2020-01-01"}, {"issue": "false"},
    ]:
        result = client.post(INVOICES, json={**BODY, **change}, headers=headers(secret))
        assert result.status_code == 422, result.json
    assert owner.get("/api/invoices").json == []
    assert client.post(INVOICES, json=BODY, headers=headers(secret)).status_code == 201


@pytest.mark.parametrize("width", [390, 1440])
def test_create_and_revoke_key_in_browser(page, live_url, width):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(7000)
    page.set_viewport_size({"width": width, "height": 860})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/settings/api")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator(".topbar").get_by_role("button", name="Create key").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Key name").fill("Sales integration")
    dialog.get_by_label("Allow this key to issue invoices").check()
    dialog.get_by_role("button", name="Create key").click()
    secret = dialog.get_by_label("Secret key").input_value()
    assert secret.startswith("joju_") and len(secret) > 50
    dialog.get_by_role("button", name="Done").click()
    expect(dialog).not_to_be_visible()
    page.reload()
    assert secret not in page.content()
    expect(page.locator(".keys-row")).to_contain_text("Sales integration")
    page.get_by_role("button", name="Revoke").click()
    dialog.get_by_role("button", name="Revoke key").click()
    expect(page.locator(".keys-revoked")).to_be_visible()
    assert not errors, errors
