"""New owner activation, and the path from an overview to the actual balances."""
import re

from playwright.sync_api import expect
from app.agreements import edition
import pytest

from test_management import workspace  # noqa: F401
from test_verification import SIGNUP, mailbox  # noqa: F401


def register(mailbox, country="CH"):
    app, letters = mailbox
    client = app.test_client()
    path = client.post("/register?lang=en", data={"accept_terms": edition(), **SIGNUP, "country": country}).location
    assert client.post(path, data={"code": letters[-1][1]}).location == "/settings"
    return client


def test_quick_setup_no_draft_or_partial_save(mailbox):
    client = register(mailbox)
    assert "mg-setup-address" in client.get("/settings").text
    assert "mg-setup-address" not in client.get("/settings").text
    assert "mg-setup-address" in client.get("/settings?start=invoice").text
    data = {"check_invoice_setup": True, "city": "Basel", "postal_code": "4001",
            "address": "Hauptstrasse 1", "branding": {"swiss_qr": True}, "iban": "CH123"}
    assert client.put("/api/profile", json=data).status_code == 422
    original = client.get("/api/profile").json
    assert not original["city"] and not original["branding"]["swiss_qr"]
    data["iban"] = "CH93 0076 2011 6238 5295 7"
    assert client.put("/api/profile", json={**data, "city": ""}).status_code == 422
    result = client.put("/api/profile", json=data)
    assert result.status_code == 200 and result.json["branding"]["swiss_qr"]
    assert result.json["next_number"] == original["next_number"]
    assert client.get("/api/invoices?kind=invoice&filing=all").json == []
    assert result.json["email"] == SIGNUP["email"]


def test_setup_outside_switzerland(mailbox):
    client = register(mailbox, "DE")
    html = client.get("/settings").text
    assert "mg-setup-address" in html and 'type="checkbox" x-model="record.branding.swiss_qr"' not in html
    assert client.get("/api/profile").json["currency"] == "EUR"
    assert client.put("/api/profile", json={"check_invoice_setup": True, "branding": {"swiss_qr": True}}).json["branding"]["swiss_qr"] is False


@pytest.mark.parametrize("width,lang", [(370,"fr"), (1240,"de")])
def test_first_owner_setup_to_invoice(page, live_url, width, lang):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width":width,"height":850})
    page.goto(live_url + "/register?lang=" + lang)
    for field, value in SIGNUP.items():
        page.fill(f'input[name={field}]', value)
    page.locator("[name=accept_terms]").check()
    page.locator("button.primary").first.click()
    page.fill("input[name=code]", "12345678")
    page.locator("button.primary").first.click()
    expect(page).to_have_url(live_url + "/settings")
    setup = page.locator(".mg-setup")
    expect(setup).to_be_visible()
    expect(page.locator(".new-invoice")).not_to_be_visible()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    expect(setup.locator("button.primary")).to_be_in_viewport()
    if lang == "de":
        setup.locator('a[href="/dashboard"]').click()
        expect(page.locator(".mg-start")).to_be_visible()
        expect(page.locator(".mg-metrics")).not_to_be_visible()
        page.locator('.mg-start a[href="/settings?start=invoice"]').click()
    for field, value in {"city":"Basel", "postal_code":"4001", "address":"Hauptstrasse 1",
                         "iban":"CH93 0076 2011 6238 5295 7"}.items():
        setup.locator(f'[x-model="record.{field}"]').fill(value)
    setup.locator('input[type="checkbox"]').check()
    assert setup.locator('[x-model="record.iban"]').evaluate('input => input.scrollWidth <= input.clientWidth')
    with page.expect_response(lambda r: r.url.endswith("/api/invoices") and r.request.method == "POST") as draft:
        setup.locator("button.primary").click()
    invoice = draft.value.json()
    assert invoice["business"]["city"] == "Basel" and invoice["branding"]["swiss_qr"]
    assert invoice["number"] == "0001" and invoice["status"] == "draft"
    expect(page).to_have_url(re.compile(r"/invoices/\d+/edit$"))
    assert not errors


def test_overview_drills_into_the_correct_currency_and_payments(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 390, "height": 820})
    page.goto(live_url + "/dashboard")
    page.locator(".mg-currency").select_option("EUR")
    page.locator("a.mg-stat.outstanding").click()
    status = page.get_by_label("Filter by status")
    expect(status).to_have_value("outstanding")
    expect(page.get_by_label("Filter by currency")).to_have_value("EUR")
    expect(page.locator("tbody tr")).to_have_count(1)
    expect(page.locator("tbody tr")).to_contain_text("INV-1045")
    page.locator(".mg-currency").select_option("CHF")
    expect(page.get_by_label("Filter by currency")).to_have_value("CHF")
    expect(page.locator("tbody tr")).to_have_count(3)
    expect(page).to_have_url(re.compile("currency=CHF"))
    page.goto(live_url + "/payments")
    page.get_by_role('link', name="Unpaid invoices").click()
    rows = page.locator("tbody tr")
    expect(rows).to_have_count(4)
    expect(rows).to_contain_text(["INV-1042", "INV-1044", "INV-1045", "INV-1047"])
    page.locator("a.mg-stat.paid").click()
    expect(status).to_have_value("received")
    expect(rows).to_have_count(4)
    expect(rows.filter(has_text="INV-1044")).to_contain_text("1,200.00")
    page.get_by_label("Search invoices").fill("Private filter")
    status.select_option("overdue")
    expect(page).to_have_url(re.compile("status=overdue"))
    assert "Private" not in page.url
    page.reload()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("INV-1042")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
