from playwright.sync_api import expect

from app.api_permissions import catalog
from app.workspace_api import PREFIX
from test_backend import app, issue, register  # noqa: F401
from test_company_delivery import connect, smtp  # noqa: F401
from test_integrations import KEYS, headers
from test_management import workspace  # noqa: F401


def custom(owner, *grants):
    resp = owner.post(KEYS, json=dict(name="Test", scope="custom", permissions=grants, expires_in_days=7))
    assert resp.status_code == 201, resp.text
    return headers(resp.json["secret"]), resp.json["key"]


def test_catalog_matches_all_registered_methods(app):
    import re
    with app.app_context():
        index = catalog()
        assert len({op["id"] for op in index.values()}) == len(index)
        covered = set()
        for rule in app.url_map.iter_rules():
            if not rule.rule.startswith((PREFIX + "/", "/api/v1/")) or "/assistant" in rule.rule:
                continue
            path = re.sub(r"<int:\w+>", "{}", rule.rule)
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                if "<extension>" in path:
                    paths = {path.replace("<extension>", fmt) for fmt in ["zip", "csv", "pdf", "xlsx"]}
                    variants = [(method, p) for p in paths if (method, p) in index]
                    assert len(variants) == 2
                    covered.update(variants)
                else:
                    assert (method, path) in index
                    covered.add((method, path))
        assert covered == set(index)


def test_preview_only_and_rotation(app, smtp):
    owner = register(app)
    url, doc = issue(owner)
    assert connect(owner).status_code == 303
    auth, key = custom(owner, "get_invoices_invoice_id_delivery", "post_invoices_invoice_id_delivery_preview")
    client = app.test_client()
    target = PREFIX + url[4:] + "/delivery"
    body = {"version": doc["version"], "link": False}
    assert client.get(target, headers=auth).status_code == 200
    assert client.post(target + "/preview", headers=auth, json=body).status_code == 200
    assert client.post(target, headers=auth, json=body).status_code == 403
    for path in ["/invoices", "/email/deliveries", "/payments", "/customers", "/payroll"]:
        assert client.get(PREFIX + path, headers=auth).status_code == 403
        assert client.head(PREFIX + path, headers=auth).status_code == 403
    assert not smtp.messages
    second = register(app, "other@example.test")
    foreign, _ = custom(second, "get_invoices_invoice_id_delivery")
    assert client.get(target, headers=foreign).status_code == 404
    auth, key = custom(owner, "post_invoices_invoice_id_delivery")
    rotated = owner.post(f'{KEYS}/{key["id"]}/rotate', json={"prefix": key["prefix"]})
    assert client.post(target, headers=auth, json=body).status_code == 401
    auth = headers(rotated.json["secret"])
    assert client.get(target, headers=auth).status_code == 403
    assert client.post(target, headers=auth, json=body).json["status"] == "accepted"
    assert len(smtp.messages) == 1
    assert owner.delete(f'{KEYS}/{key["id"]}').status_code == 200
    assert client.post(target, headers=auth, json=body).status_code == 401


def test_invalid_grants_and_purpose_restrictions(app):
    from app.integrations import ApiKey, _controlled_hash, _hash, _scoped_hash

    owner = register(app)
    client = app.test_client()
    for grants in [[], None, ["getInvoice"], ["*"], [[]], "all", ["get_payments"] * 2]:
        response = owner.post(KEYS, json=dict(name="test", scope="custom", permissions=grants, expires_in_days=5))
        assert response.status_code == 422
    assert owner.post(KEYS, json=dict(name="test", scope="custom", permissions=["get_invoices"])).status_code == 422
    data = dict(name="Costs", scope="expenses", permissions=["listExpenses"])
    resp = owner.post(KEYS, json=data)
    auth = headers(resp.json["secret"])
    with app.app_context():
        secret = resp.json["secret"]
        stored = ApiKey.query.filter_by(id=resp.json["key"]["id"]).one()
        assert stored.token_hash not in {_hash(secret), _scoped_hash(secret), _controlled_hash(secret)}
    assert client.post("/api/v1/expenses", headers=auth, json={}).status_code == 403
    assert client.get(PREFIX + "/expenses", headers=auth).status_code == 403
    assert client.get("/api/v1/expenses?month=2026-01&currency=CHF", headers=auth).status_code == 200
    assert owner.post(KEYS, json=data | dict(permissions=["createInvoice"])).status_code == 422


def test_custom_key_browser(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 375, "height": 812})
    page.goto(live_url + "/settings/api")
    page.locator(".topbar").get_by_role("button", name="Create key").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Key name").fill("Print orders")
    dialog.get_by_label("Custom access").check()
    dialog.get_by_label("Find an operation").fill("get_invoices_id_pdf")
    dialog.locator('input[value=get_invoices_id_pdf]').check()
    dialog.locator('select[x-model=duration]').select_option("30")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth")
    dialog.get_by_role("button", name="Create key").click()
    expect(dialog.get_by_label("Secret key")).to_be_visible()
    assert page.request.get(live_url + KEYS).json()[0]["permissions"] == ["get_invoices_id_pdf"]


def test_custom_costs_do_not_reveal_payroll_without_overview(app):
    owner = register(app)
    client = app.test_client()
    path = PREFIX + "/expenses?month=2026-02&currency=CHF"
    for grants, visible in (([], False), (["get_payroll_slip_id_pdf"], False), (["get_payroll"], True)):
        auth, _ = custom(owner, "get_expenses", *grants)
        result = client.get(path, headers=auth)
        assert result.status_code == 200
        assert ("payroll" in result.json) == visible
