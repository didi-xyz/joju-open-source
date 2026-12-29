"""Only an owner can offset an incorrectly entered payment. Nothing moves at a bank."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from playwright.sync_api import expect

from app.extensions import db
from app.i18n import business_today
from app.models import AuditEvent, Membership, Payment
from test_backend import app, issue, register  # noqa: F401
from test_public_demo import demo_app, start  # noqa: F401
from test_reconciliation import SAMPLE, company, invoice, upload  # noqa: F401
from test_reports import csv_rows


def correction(path, doc, index=0):
    payment_id = doc["payments"][index]["id"]
    return f"{path}/payments/{payment_id}/correct", {"version": doc["version"], "reason": "Wrong invoice"}


def test_correction_restores_balance_and_history(app):
    client = register(app)
    path, doc = issue(client)
    yesterday = (business_today() - timedelta(days=1)).isoformat()
    paid = client.post(path + "/payments", json={
        "amount": "108.10", "method": "Cash", "reference": "Desk", "date": yesterday,
    }).json
    original, = paid["payments"]
    assert paid["status"] == "paid" and paid["correctable_payment_ids"] == [original["id"]]
    endpoint, body = correction(path, paid)
    for invalid in ({"version": doc["version"]}, {"reason": " "}, {"reason": "a" * 241}, {"amount": "5"}):
        assert client.post(endpoint, json={**body, **invalid}).status_code in (409, 422)
    result = client.post(endpoint, json=body)
    assert result.status_code == 200
    updated = result.json
    assert updated["status"] == "issued" and updated["version"] > paid["version"]
    assert updated["totals"]["balance"] == "108.10" and updated["totals"]["paid"] == "0.00"
    assert updated["correctable_payment_ids"] == []
    prior, offset = updated["payments"]
    assert prior == {**original, "reversed": True}
    assert offset["amount"] == "-108.10" and offset["date"] == business_today().isoformat()
    assert offset["method"] == "Cash" and offset["reverses_id"] == prior["id"]
    assert offset["reference"] == body["reason"]
    for index, row in enumerate(updated["payments"]):
        assert client.get(f'/payments/{row["id"]}/receipt').status_code == 409
        attempt, again = correction(path, updated, index)
        assert client.post(attempt, json=again).status_code == 409
    assert client.get("/api/payments").json == [offset, prior]
    row, = csv_rows(client)
    assert (row["Paid"], row["Balance"], row["Status"]) == ("0.00", "108.10", "issued")
    with app.app_context():
        event = AuditEvent.query.filter_by(action="payment_reversed").one()
        assert event.invoice_id == paid["id"] and event.actor_id == Membership.query.one().user_id
        assert event.details["reverses_id"] == prior["id"] and body["reason"] in event.details["detail"]
    replacement = client.post(path + "/payments", json={"amount": "15"}).json
    assert replacement["status"] == "partial" and replacement["totals"]["balance"] == "93.10"
    assert replacement["correctable_payment_ids"] == [replacement["payments"][-1]["id"]]


def test_correction_scopes_owner_and_invoice(app):
    client, other = register(app), register(app, "other@example.test")
    path, doc = issue(client)
    paid = client.post(path + "/payments", json={"amount": "20"}).json
    endpoint, body = correction(path, paid)
    assert other.post(endpoint, json=body).status_code == 404
    another, second = issue(client)
    assert client.post(endpoint.replace(path, another), json={**body, "version": second["version"]}).status_code == 409
    with app.app_context():
        owner = Membership.query.filter_by(organization_id=Payment.query.one().organization_id).one()
        owner.role, owner.permissions = "editor", ["payments", "invoices"]
        db.session.commit()
    assert "correctable_payment_ids" not in client.get(path).json
    assert "correct-payment" not in client.get(f'/invoices/{doc["id"]}').text
    assert client.post(endpoint, json=body).status_code == 403
    assert client.get(path).json["totals"]["paid"] == "20.00"


def test_correction_blocks_camt_credit(company):
    doc = invoice(company)
    preview = upload(company, SAMPLE)
    upload(company, SAMPLE, preview["token"])
    path = f'/api/invoices/{doc["id"]}'
    paid = company.get(path).json
    assert paid["correctable_payment_ids"] == []
    endpoint, body = correction(path, paid)
    assert company.post(endpoint, json=body).status_code == 409
    assert company.get(path).json["status"] == "paid"
    assert len(company.get("/api/payments").json) == 1


def test_concurrent_correction_appends_only_one_offset(app):
    client = register(app)
    path, _ = issue(client)
    paid = client.post(path + "/payments", json={"amount": "20"}).json
    endpoint, body = correction(path, paid)
    cookie = client.get_cookie(app.config["SESSION_COOKIE_NAME"])

    def correct(_):
        browser = app.test_client()
        browser.set_cookie(cookie.key, cookie.value)
        return browser.post(endpoint, json=body).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(correct, range(2))) == [200, 409]
    assert client.get(path).json["totals"]["paid"] == "0.00"
    assert len(client.get("/api/payments").json) == 2


def test_demo_can_correct_and_exit(demo_app):
    demo = start(demo_app)
    sample, = demo.get("/api/payments").json
    path = f'/api/invoices/{sample["invoice_id"]}'
    endpoint, body = correction(path, demo.get(path).json)
    assert demo.post(endpoint, json=body).status_code == 200
    assert demo.post("/demo/leave").status_code == 303
    with demo_app.app_context():
        assert Payment.query.count() == 0


def test_correction_requires_reason_and_confirmation_on_mobile(page, live_url):
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(live_url + "/?lang=en")
    page.locator(".try-demo button").click()
    page.wait_for_url("**/dashboard")
    sample, = page.request.get(live_url + "/api/payments").json()
    page.goto(live_url + f'/invoices/{sample["invoice_id"]}')
    action = page.get_by_role("button", name="Correct entry")
    action.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("No money is transferred or refunded.")
    dialog.get_by_role("button", name="Cancel").click()
    action.click()
    confirm = dialog.get_by_role("button", name="Reverse entry")
    confirm.click()
    expect(dialog).to_be_visible()
    dialog.get_by_label("Reason for correction").fill("Incorrect amount")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    confirm.click()
    expect(dialog).not_to_be_visible()
    expect(action).to_have_count(0)
    expect(page.get_by_role("button", name="Record payment")).to_be_visible()
    expect(page.locator(".mg-timeline")).to_contain_text("Incorrect amount")
    page.reload()
    expect(page.locator(".mg-timeline")).to_contain_text("Payment reversed")
    expect(action).to_have_count(0)
