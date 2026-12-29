"""Per-connection permissions, lifecycle, monetary limits, and activity privacy."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from playwright.sync_api import expect

from app.automations import AutomationSettings
from app.extensions import db
from app.integrations import ApiInvoice, ApiKey, _hash, _scoped_hash, active_key, require_permission
from app.models import AuditEvent, Invoice, Membership, utcnow
from test_business_api import COSTS, RENT
from test_integrations import BODY, INVOICES, KEYS, application, headers, register  # noqa: F401


def connection(owner, **changes):
    response = owner.post(KEYS, json={"name": "Billing", **changes})
    assert response.status_code == 201, response.text
    assert "no-store" in response.headers["Cache-Control"]
    return response.json["key"], headers(response.json["secret"])


def test_rotate_is_atomic_permanent_and_tenant_bound(application):
    owner = register(application)
    other = register(application, "other")
    key, old = connection(owner, can_issue=True, expires_in_days=7, max_amount="260", limit_currency="CHF")
    client = application.test_client()
    request = {**BODY, "issue": True}
    invoice = client.post(INVOICES, headers=old, json=request)
    assert invoice.status_code == 201
    endpoint = f"{KEYS}/{key['id']}"
    rotation = {"prefix": key["prefix"]}
    assert other.post(endpoint + "/rotate", json=rotation).status_code == 404
    assert other.get(endpoint + "/activity").status_code == 404
    assert owner.post(endpoint + "/rotate", json={**rotation, "scope": "payroll"}).status_code == 422
    changed = owner.post(endpoint + "/rotate", json=rotation)
    assert changed.status_code == 200
    replacement = changed.json["key"]
    assert replacement["prefix"] != key["prefix"]
    for field in ("id", "name", "scope", "can_issue", "expires_at", "max_amount", "limit_currency"):
        assert replacement[field] == key[field]
    assert owner.post(endpoint + "/rotate", json=rotation).status_code == 409
    auth = headers(changed.json["secret"])
    assert client.get(invoice.headers["Location"], headers=auth).json == invoice.json
    assert client.post(INVOICES, headers=old, json=request).status_code == 401
    assert client.get(invoice.headers["Location"], headers=old).status_code == 401
    replay = client.post(INVOICES, headers=auth, json=request)
    assert replay.status_code == 200 and replay.json == invoice.json
    assert client.post(INVOICES, headers=auth, json=BODY).status_code == 409
    assert owner.delete(endpoint).status_code == 200
    assert owner.post(endpoint + "/rotate", json={"prefix": replacement["prefix"]}).status_code == 409
    assert client.post(INVOICES, headers=auth, json=request).status_code == 401
    history = owner.get(endpoint + "/activity")
    assert [event["operation"] for event in history.json] == [
        "revoked", "POST /api/v1/invoices", "GET /api/v1/invoices/<int:invoice_id>",
        "rotated", "POST /api/v1/invoices", "created",
    ]
    with application.app_context():
        assert Invoice.query.count() == ApiInvoice.query.count() == 1
        log = history.text + str([row.details for row in AuditEvent.query.all()])
        assert all(value not in log for value in (changed.json["secret"], old["Authorization"][7:], "Alpine AG"))


def test_expired_key_renewal_requires_positive_duration_and_original_role(application):
    owner = register(application)
    key, old = connection(owner, scope="expenses", expires_in_days=1)
    endpoint = f"{KEYS}/{key['id']}/rotate"
    body = {"prefix": key["prefix"]}
    with application.app_context():
        stored = ApiKey.query.one()
        assert stored.token_hash not in {_hash(old["Authorization"][7:]), _scoped_hash(old["Authorization"][7:])}
        assert active_key(stored)
        stored.expires_at = utcnow() - timedelta(seconds=2)
        db.session.commit()
        assert not active_key(stored)
    assert owner.get(KEYS).json[0]["expired"]
    assert owner.post(COSTS, headers=old, json=RENT).status_code == 401
    for duration in ({}, {"expires_in_days": 0}, {"expires_in_days": 366}, {"expires_in_days": False}):
        assert owner.post(endpoint, json={**body, **duration}).status_code == 422
    result = owner.post(endpoint, json={**body, "expires_in_days": 90})
    assert not result.json["key"]["expired"]
    new = headers(result.json["secret"])
    assert owner.post(COSTS, headers=new, json=RENT).status_code == 201
    with application.app_context():
        Membership.query.update({"role": "editor"})
        db.session.commit()
        assert not active_key(ApiKey.query.one())
    assert owner.post(endpoint, json={"prefix": result.json["key"]["prefix"]}).status_code == 403
    assert owner.get(f"{KEYS}/{key['id']}/activity").status_code == 403
    assert owner.post(COSTS, headers=new, json=RENT).status_code == 401


def test_assistant_scope_explicit_grants_and_dedicated_receipt_key(application):
    owner = register(application)
    for invalid in [
        {"scope": "assistant"}, {"scope": "assistant", "permissions": []},
        {"scope": "assistant", "permissions": ["reminder_drafts"]},
        {"scope": "assistant", "permissions": ["payroll"]}, {"scope": "assistant", "permissions": "invoices"},
        {"scope": "assistant", "permissions": ["customers", "customers"]},
        {"scope": "assistant", "permissions": ["invoices"], "can_issue": True},
        {"scope": "assistant", "permissions": ["invoices"], "can_manage": True},
        {"scope": "assistant", "permissions": ["invoices"], "limit_currency": "CHF", "max_amount": "10"},
        {"scope": "receipt_upload", "permissions": ["receipts"]},
        {"scope": "receipt_upload", "can_issue": True}, {"permissions": ["customers"]},
        {"scope": "bank", "limit_currency": "EUR", "max_amount": "1"},
        {"max_amount": "1"}, {"max_amount": 0, "limit_currency": "CHF"},
        {"max_amount": "1.001", "limit_currency": "CHF"}, {"max_amount": "2", "limit_currency": "ABC"},
    ]:
        assert owner.post(KEYS, json={"name": "Attempt", **invalid}).status_code == 422
    grants = ["customers", "invoice_drafts", "payments"]
    key, assistant = connection(owner, scope="assistant", permissions=grants, max_amount="10", limit_currency="CHF")
    assert key["permissions"] == grants and not key["can_issue"]
    _, upload = connection(owner, scope="receipt_upload")
    with application.app_context():
        stored = ApiKey.query.filter_by(scope="assistant").one()
        require_permission(stored, "customers")
        from werkzeug.exceptions import Forbidden
        with pytest.raises(Forbidden):
            require_permission(stored, "invoices")
        with pytest.raises(Forbidden):
            require_permission(ApiKey.query.filter_by(scope="receipt_upload").one(), "receipts")
    for auth in (assistant, upload):
        assert owner.post(INVOICES, headers=auth, json=BODY).status_code == 403
        assert owner.post(COSTS, headers=auth, json=RENT).status_code == 403
        assert owner.get("/api/v1/bank-imports", headers=auth).status_code == 403


def test_limited_keys_compare_calculated_totals_and_rollback(application):
    owner = register(application)
    _, auth = connection(owner, max_amount="259.44", limit_currency="CHF", can_issue=True)
    _, expenses = connection(owner, scope="expenses", max_amount="100", limit_currency="CHF")
    client = application.test_client()
    for change in ({"shipping": "0.01"}, {"currency": "EUR"}):
        assert client.post(INVOICES, headers=auth, json={**BODY, **change}).status_code == 403
    issued = client.post(INVOICES, headers=auth, json={**BODY, "issue": True})
    assert issued.status_code == 201 and issued.json["number"] == "0001"
    reminders = issued.json["reminders_url"]
    assert client.post(reminders, headers=auth, json={"level": 1, "fee": "0.01"}).status_code == 403
    assert client.get(reminders, headers=auth).json["history"] == []
    assert client.post(reminders, headers=auth, json={"level": 1}).status_code == 201
    for change in ({"amount": "100.01"}, {"currency": "EUR"}):
        assert client.post(COSTS, headers=expenses, json={**RENT, **change}).status_code == 403
    assert client.post(COSTS, headers=expenses, json=RENT).status_code == 201


def test_pause_blocks_access_but_not_owner_control_or_resume(application):
    owner = register(application)
    key, old = connection(owner)
    client = application.test_client()
    invoice = client.post(INVOICES, headers=old, json=BODY).headers["Location"]
    with application.app_context():
        stored = ApiKey.query.one()
        db.session.add(AutomationSettings(organization_id=stored.organization_id, paused=True))
        db.session.commit()
        assert not active_key(stored)
    assert client.get(invoice, headers=old).status_code == 403
    assert client.post(INVOICES, headers=old, json=BODY).status_code == 403
    change = owner.post(f"{KEYS}/{key['id']}/rotate", json={"prefix": key["prefix"]})
    auth = headers(change.json["secret"])
    assert client.post(INVOICES, headers=auth, json=BODY).status_code == 403
    with application.app_context():
        AutomationSettings.query.update({"paused": False})
        db.session.commit()
    assert client.post(INVOICES, headers=auth, json=BODY).status_code == 200
    assert client.get(invoice, headers=old).status_code == 401
    for _ in range(23):
        assert client.get(invoice + "?sensitive=hidden", headers=auth).status_code == 200
    activity = owner.get(f"{KEYS}/{key['id']}/activity")
    assert len(activity.json) == 20 and "hidden" not in activity.text


def test_rotation_race_cannot_disclose_two_active_secrets(application):
    owner = register(application)
    key, _ = connection(owner)
    with owner.session_transaction() as session:
        snapshot = dict(session)

    def rotate(_):
        browser = application.test_client()
        with browser.session_transaction() as session:
            session.update(snapshot)
        return browser.post(f"{KEYS}/{key['id']}/rotate", json={"prefix": key["prefix"]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(rotate, range(2)))
    assert sorted(result.status_code for result in results) == [200, 409]


def test_mobile_assistant_key_rotation_and_activity(page, live_url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(8000)
    page.set_viewport_size({"width": 340, "height": 730})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/settings/api")
    page.locator(".topbar").get_by_role("button", name="Create key").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Key name").fill("Assistant")
    dialog.get_by_label("Automations & AI assistants").check()
    create = dialog.get_by_role("button", name="Create key")
    expect(create).to_be_disabled()
    dialog.get_by_label("Customers", exact=True).check()
    dialog.get_by_label("Invoice drafts").check()
    dialog.get_by_label("Limit per transaction").fill("222")
    dialog.get_by_label("Currency").select_option("CHF")
    dialog.get_by_label("Validity").select_option("30")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    create.click()
    original = dialog.get_by_label("Secret key").input_value()
    dialog.get_by_role("button", name="Done").click()
    row = page.locator(".keys-row")
    expect(row).to_contain_text("Customers")
    expect(row).to_contain_text("CHF 222.00")
    row.get_by_role("button", name="Rotate key").click()
    dialog.get_by_role("button", name="Rotate key").click()
    assert dialog.get_by_label("Secret key").input_value() != original
    dialog.get_by_role("button", name="Done").click()
    row.get_by_role("button", name="Activity").click()
    expect(dialog).to_contain_text("Key rotated")
    dialog.get_by_role("button", name="Close").click()
    assert original not in page.content()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert not errors, errors
