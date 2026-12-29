"""High-trust keys never inherit the browser identity or administrator controls."""
from datetime import date
import json

from app.automations import _next_date, run_due
from app.extensions import db
from app.i18n import business_today
from app.models import Membership
from app.workspace_api import HANDLERS, PREFIX
from test_backend import app, issue, register  # noqa: F401
from test_company_delivery import connect, oid, smtp  # noqa: F401
from test_integrations import KEYS, headers, new_key
from test_management import workspace  # noqa: F401


def permit(owner):
    response = owner.post(KEYS, json={"name": "ERP", "scope": "workspace", "full_access": True,
                                      "expires_in_days": 30})
    assert response.status_code == 201, response.json
    return headers(response.json["secret"]), response.json["key"]["id"]


def test_explicit_administrator_approval_and_revoke(app):
    owner = register(app)
    for data in ({"scope": "workspace", "expires_in_days": 30}, {"scope": "workspace", "full_access": True},
                 {"scope": "invoices", "full_access": True}):
        assert owner.post(KEYS, json={"name": "test", **data}).status_code == 422
    limited, _ = new_key(owner, True)
    auth, key_id = permit(owner)
    client = app.test_client()
    assert owner.get(PREFIX + "/customers").status_code == 401
    assert client.get(PREFIX + "/customers", headers=headers(limited)).status_code == 403
    for url in ("/settings/keys", "/settings/email", "/auth", "/admin", "/settings/access", "/chat"):
        assert client.get(PREFIX + url, headers=auth).status_code == 404
    assert client.get(PREFIX + "/profile", headers=auth).status_code == 200
    assert client.get("/api/profile", headers=auth).status_code == 401
    assert client.get(PREFIX + "/profile?workspace=9999", headers=auth).status_code == 409
    assert owner.delete(f"{KEYS}/{key_id}").status_code == 200
    assert client.get(PREFIX + "/profile", headers=auth).status_code == 401


def test_company_only_even_with_browser_cookie_and_live_demotion(app):
    owner = register(app)
    other = register(app, "other@work.test")
    auth, _ = permit(owner)
    path, doc = issue(owner)
    other_path, _ = issue(other)
    url = PREFIX + path[4:]
    assert other.get(url, headers=auth).json["number"] == doc["number"]
    assert other.get(PREFIX + other_path[4:], headers=auth).status_code == 404
    assert other.get(url + "/pdf", headers=auth).data.startswith(b"%PDF")
    assert other.get(other_path).status_code == 200
    assert other.post(PREFIX + "/customers", headers=auth, json={"name":"Scoped customer"}).status_code == 201
    assert not any(r["name"] == "Scoped customer" for r in other.get("/api/customers").json)
    assert any(r["name"] == "Scoped customer" for r in owner.get("/api/customers").json)
    assert owner.post("/automations/rules?workspace=" + str(oid(owner)), data={
        "version":0, "action":"pause"}).status_code == 303
    assert other.get(url, headers=auth).status_code == 403
    with app.app_context():
        Membership.query.filter_by(organization_id=oid(owner)).one().role = "editor"
        db.session.commit()
    assert other.get(url, headers=auth).status_code == 401
    assert owner.post(KEYS, json={"name":"attempt","full_access":True,"scope":"workspace",
                                  "expires_in_days":30}).status_code == 403


def test_full_access_draft_to_pdf_and_scheduler(app):
    owner = register(app)
    auth, _ = permit(owner)
    client = app.test_client()
    app.config["WTF_CSRF_ENABLED"] = True
    result = client.post(PREFIX + "/invoices", headers=auth, json={"client_id":"erp-100003"})
    assert result.status_code == 201, result.json
    doc = result.json
    path = PREFIX + f'/invoices/{doc["id"]}'
    data = {"version":doc["version"], "customer":{"name":"Jo","email":"test@example.test"},
            "items":[{"name":"Consulting","quantity":"2","price":"14"}]}
    saved = client.put(path, headers=auth, json=data)
    assert saved.status_code == 200
    assert client.put(path, headers=auth, json=data).status_code == 409
    issued = client.post(path + "/issue", headers=auth, json={"version":saved.json["version"]})
    assert issued.json["state"] == "issued"
    assert client.get(path + "/pdf", headers=auth).data.startswith(b"%PDF")
    assert owner.put("/api/profile", json={"name":"test"}).status_code == 400
    first = business_today()
    rule = {"action":"start","first":first.isoformat(),"months":3,"source":doc["id"],
            "version":0,"auto_issue":True}
    created = client.post(PREFIX + "/schedules", headers=auth, json=rule)
    assert created.status_code == 200, created.json
    assert client.post(PREFIX + "/schedules", headers=auth, json=rule).status_code == 409
    with app.app_context():
        assert run_due() == (1, 0)
        assert run_due() == (0, 0)
    assert client.get(PREFIX + "/schedules", headers=auth).json[0]["next_date"] == _next_date(first, first.day, 3).isoformat()
    invoices = client.get(PREFIX + "/invoices", headers=auth).json
    assert len(invoices) == 2 and all(row["state"] == "issued" for row in invoices)
    assert _next_date(date(2028,2,29), 29, 12) == date(2029,2,28)
    assert _next_date(date(2027,11,30), 31, 3) == date(2028,2,29)


def test_workspace_send_idempotent_and_controlled(app, smtp):
    owner = register(app)
    auth, _ = permit(owner)
    client = app.test_client()
    url, doc = issue(owner)
    path = PREFIX + url[4:] + "/delivery"
    data = {"version":doc["version"]}
    assert client.post(path, headers=auth, json=data).status_code == 409
    assert connect(owner).status_code == 303
    assert client.post(path, headers=auth, json={**data, "recipient":"bad-address"}).status_code == 422
    assert client.get(path, headers=auth).json["recipient"] == "alex@example.test"
    delivered = client.post(path, headers=auth, json=data)
    assert delivered.status_code == 200 and delivered.json["status"] == "accepted"
    assert client.post(path, headers=auth, json=data).json == delivered.json
    assert client.post(path, headers=auth, json={**data,"body":"different"}).status_code == 409
    assert len(smtp.messages) == 1
    assert client.get(path, headers=auth).json["history"] == [delivered.json]


def test_workspace_schema_is_public_and_complete(app):
    client = app.test_client()
    spec = client.get("/api-docs/workspace.json").json
    assert spec["security"] == [{"workspaceKey":[]}]
    assert len(spec["paths"]) > 75
    ids = [op["operationId"] for path in spec["paths"].values() for op in path.values()]
    assert len(set(ids)) == len(ids)
    handlers = {f"{group}.{ep}" for group, names in HANDLERS.items() for ep in names.split()}
    assert handlers <= set(app.extensions["workspace_api"].values())
    # Only webhook creation and rotation return a signing secret. Documentation
    # may include the fixed all-zero placeholder but never a live credential.
    import re
    public = json.dumps(spec)
    assert not re.search(r"joju_[0-9a-f]{10}_|joat_[A-Za-z0-9_-]{43}|client_secret", public)
    assert set(re.findall(r"whsec_[A-Za-z0-9+/=]+", public)) == {"whsec_" + "A"*43 + "="}
    assert {key for key,schema in spec["components"]["schemas"].items()
            if "secret" in schema.get("properties", {})} == {"WebhookSecret"}
    assert {(method, path) for path,methods in spec["paths"].items() for method,op in methods.items()
            if "#/components/schemas/WebhookSecret" in json.dumps(op["responses"])} == {
                ("post","/webhooks"), ("post","/webhooks/{endpoint_id}/rotate")}
    for path in spec["paths"]:
        assert client.get(PREFIX + path.replace("{id}", "1")).status_code in (401, 404, 405)


def test_browser_key_warnings_and_invoice_recurrence(workspace, live_url):
    from playwright.sync_api import expect
    page = workspace
    page.set_viewport_size({"width":375, "height":820})
    page.goto(live_url + "/settings/api")
    page.locator(".topbar").get_by_role("button", name="Create key").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Key name").fill("Internal QA")
    dialog.locator("input[value=workspace]").check()
    expect(dialog.get_by_text("I authorize full access")).to_be_visible()
    assert not dialog.locator("form").evaluate("f => f.checkValidity()")
    dialog.get_by_label("I authorize full access").check()
    dialog.locator(".keys-expiry select").select_option("7")
    dialog.get_by_role("button", name="Create key").click()
    expect(dialog.get_by_label("Secret key")).to_be_visible()
    dialog.get_by_role("button", name="Done").click()
    page.goto(live_url + "/invoices")
    expect(page.get_by_role("link", name="Recurring", exact=True)).to_be_visible()
    rows = page.request.get(live_url + "/api/invoices").json()
    row = next(r for r in rows if r["state"]=="issued")
    page.goto(live_url + f'/invoices/{row["id"]}')
    page.get_by_role("link", name="Recurring invoice", exact=True).click()
    expect(page.locator("input[name=number]")).to_have_value(row["number"])
    page.locator("select[name=months]").select_option("6")
    page.locator("input[name=auto_issue]").check()
    page.locator(".queue-fields button").click()
    expect(page.locator(".queue-entry").filter(has_text="Every six months")).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
