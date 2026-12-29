from playwright.sync_api import expect

from app.extensions import db
from app.models import Invoice, Organization, Payment
from app.presence import public_views
from test_backend import app, issue, register  # noqa: F401
from test_workspace_api import permit

ROOT = "/api/sandbox"
START = ROOT + "/sessions"
INVOICE = ROOT + "/v1/invoices/1"
WORK = ROOT + "/workspace/v1"


def begin(client):
    response = client.post(START, json={})
    assert response.status_code == 201, response.text
    assert response.json["expires_in"] == 1800 and response.headers["Cache-Control"] == "private, no-store"
    return {"Authorization": "Bearer " + response.json["token"], "Idempotency-Key": "sample-order"}


def test_private_disposable_and_independent_of_cookies(app):
    owner = register(app)
    url, real = issue(owner)
    auth, _ = permit(owner)
    assert owner.post(START, headers=auth, json={}).status_code == 400
    assert owner.get(INVOICE, headers=auth).status_code == 401
    a, b = begin(owner), begin(owner)
    client = app.test_client()
    assert client.get("/api/v1/invoices/1", headers=a).status_code == 401
    assert client.get("/api/workspace/v1/invoices", headers=b).status_code == 401
    document = owner.get(INVOICE, headers=a).json
    assert document["customer"]["email"] == "buyer@example.test"
    assert document["pdf_url"] == INVOICE + "/pdf"
    assert client.get(INVOICE + "/pdf", headers=a).data.startswith(b"%PDF")
    body = dict(version=document["version"], amount="50.00", reference="test")
    path = WORK + "/invoices/1/payments"
    posted = client.post(path, json=body, headers=a)
    assert posted.status_code == 200, posted.text
    assert client.post(path, json=body, headers=a).status_code == 200
    assert client.get(INVOICE, headers=a).json["totals"]["balance"] == "190.00"
    assert client.get(INVOICE, headers=b).json["totals"]["balance"] == "240.00"
    assert client.delete(START, headers=a).status_code == 204
    assert owner.get(INVOICE, headers=a).status_code == 401
    assert owner.get(INVOICE, headers=b).status_code == 200
    assert owner.get(url).json["customer"] == real["customer"]
    with app.app_context():
        assert Organization.query.count() == Invoice.query.count() == 1
        assert not Payment.query.count()
        actions = public_views()["actions"]
        assert actions["sandbox"]["today"] == 2
        assert actions["pdf"]["today"] == 0


def test_previous_sandbox_schema_requires_a_fresh_session(app):
    from app.integrations import _hash

    client = app.test_client()
    headers = begin(client)
    storage = app.extensions["sandbox_sessions"].local
    with app.app_context():
        digest = _hash(headers["Authorization"].removeprefix("Bearer "))
    storage["joju:sandbox:v1:" + digest] = storage.pop("joju:sandbox:v2:" + digest)
    assert client.get(INVOICE, headers=headers).status_code == 401
    assert client.get(ROOT + "/inbox", headers=headers).status_code == 401
    assert client.get(INVOICE, headers=begin(client)).status_code == 200


def test_sandbox_forbids_outbound_and_limits_input(app, monkeypatch):
    client = app.test_client()
    auth = begin(client)
    state = client.get(WORK + "/invoices/1/delivery", headers=auth).json
    version = {"version": state["version"]}
    assert client.post(WORK + "/invoices/1/delivery/preview", headers=auth, json=version).json["attachments"]
    for path in ["/invoices/1/share", "/profile", "/schedules", "/payroll/generate",
                 "/settings/webhooks", "/receipts", "/bank-imports/confirm"]:
        assert client.post(WORK + path, headers=auth, json=version).status_code == 404
    assert client.post(ROOT + "/v1/invoices", json={"padding": "x" * 66000}, headers=auth).status_code == 413
    assert client.get(WORK + "/email/deliveries", headers=auth).json["items"] == []
    assert client.get(WORK + "/invoices?kind=quote", headers=auth).json[0]["id"] == 2
    assert client.get(ROOT + "/v1/invoices/2", headers=auth).status_code == 404
    assert client.get(INVOICE, headers=auth).status_code == 200
    from app import api_sandbox
    now = api_sandbox.time.time()
    monkeypatch.setattr(api_sandbox.time, "time", lambda: now + 1801)
    assert client.get(INVOICE, headers=auth).status_code == 401
    with app.app_context():
        assert db.session.query(Organization).count() == 0


def test_sandbox_draft_retry_and_expense(app):
    client = app.test_client()
    auth = begin(client)
    path = ROOT + "/v1/invoices"
    assert client.post(path, json={}, headers=auth).status_code == 422
    data = dict(customer={"name":"Store"}, notes="/api/v1/support", items=[{"name":"Coaching", "price":"25"}])
    first = client.post(path, json=data, headers=auth)
    assert first.status_code == 201 and first.headers["Location"] == path + "/3"
    assert first.json["notes"] == data["notes"]
    assert client.post(path, json=data, headers=auth).status_code == 200
    assert client.post(path, json=data | {"title":"Changed"}, headers=auth).status_code == 409
    assert len(client.get(WORK + "/invoices", headers=auth).json) == 2
    added = client.post(ROOT + "/v1/expenses", headers=auth,
                        json=dict(label="Rent", currency="CHF", amount="12.34", start_date="2026-05-02"))
    assert added.status_code == 201, added.text
    assert client.get(ROOT + "/v1/expenses?currency=CHF&month=2026-05", headers=auth).status_code == 200
    version = client.get(INVOICE, headers=auth).json["version"]
    history = client.post(WORK + "/invoices/1/reminders", headers=auth, json=dict(version=version, level=1))
    pdf = history.json["history"][0]["pdf_url"]
    assert pdf.startswith(WORK + "/invoices/1/reminders/")
    assert client.get(pdf, headers=auth).data.startswith(b"%PDF")


def test_interactive_examples(page, live_url):
    page.set_viewport_size({"width":375,"height":810})
    page.goto(live_url+"/api-docs?lang=en#sandbox")
    panel = page.locator("#sandbox")
    for name in ("read", "draft", "payment", "email", "quotes", "expenses"):
        panel.locator("#sb-example").select_option(name)
        panel.locator("#sb-run").click()
        expect(panel.locator("#sb-result")).to_be_visible()
        assert panel.locator("#sb-status").inner_text() in ("HTTP 200","HTTP 201")
        assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth")
    panel.locator("#sb-end").click()
    expect(panel.locator("#sb-end")).to_be_hidden()
    assert "joju_test_" not in page.content()
