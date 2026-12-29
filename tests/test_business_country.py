"""Country selection and QR eligibility across signup, drafts and issuance."""
import re
import unicodedata
from uuid import uuid4

from joju_mailbox import confirm_in_browser, verified_post
from playwright.sync_api import expect
import pytest

from app import create_app
from app.extensions import db
from app.i18n import COUNTRY_CODES, country_options
from app.models import DocumentTemplate


@pytest.fixture
def client():
    app = create_app({
        "TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "RATELIMIT_ENABLED": False, "SECRET_KEY": "test-business-location", "SMTP_HOST": None,
    })
    with app.app_context():
        db.create_all()
    yield app.test_client()
    with app.app_context():
        db.engine.dispose()


def register(client, country):
    return verified_post(client, "/register", data={
        "name": "Alix", "company": "Studio", "email": "studio@example.test",
        "password": "country-test", "country": country,
    })


@pytest.mark.parametrize("lang, label", [
    ("en", "Switzerland"), ("de", "Schweiz"), ("it", "Svizzera"), ("fr", "Suisse"),
])
def test_switzerland_first_localized_and_alphabetical(lang, label):
    first, *rest = country_options(lang)
    assert first == ("CH", label)
    assert {"AT", "FR", "DE", "XK"} <= dict(rest).keys() and len(rest) == len(COUNTRY_CODES) - 1
    names = ["".join(c for c in unicodedata.normalize("NFD", name.casefold())
                     if not unicodedata.combining(c)) for _, name in rest]
    assert names == sorted(names)


def test_company_location_is_validated_and_cannot_be_bypassed_by_chf_or_a_swiss_sender(client):
    assert register(client, "ZZ").status_code == 422
    assert register(client, "at").location == "/settings"
    profile = client.get("/api/profile").json
    assert (profile["country"], profile["currency"], profile["branding"]["template"]) == ("AT", "EUR", "modern")
    assert client.put("/api/profile", json={"country": ""}).status_code == 422
    saved = client.put("/api/profile", json={"currency": "CHF", "branding": {"swiss_qr": True}}).json
    assert not saved["branding"]["swiss_qr"]
    assert "Include Swiss QR-bill" not in client.get("/invoices/new").text
    customer = client.post("/api/customers", json={"name": "New customer"}).json
    assert (customer["country"], customer["currency"]) == ("AT", "CHF")
    doc = client.post("/api/invoices", json={"client_id": uuid4().hex}).json
    assert doc["business"]["country"] == "AT" and not doc["branding"]["swiss_qr"]
    doc["branding"]["swiss_qr"] = True
    doc["business"]["country"] = "CH"
    assert "qr-slip" not in client.post("/api/preview", json=doc).json["html"]
    assert not client.put(f'/api/invoices/{doc["id"]}', json=doc).json["branding"]["swiss_qr"]


def test_api_uses_company_location_with_legacy_template(client):
    assert register(client, "DE").status_code == 302
    with client.application.app_context():
        template = DocumentTemplate.query.one()
        template.settings = {**template.settings, "swiss_qr": True}
        db.session.commit()
    assert not client.get("/api/profile").json["branding"]["swiss_qr"]
    token = client.post("/api/settings/keys", json={"name": "Test", "can_issue": True}).json["secret"]
    response = client.application.test_client().post("/api/v1/invoices", json={
        "customer": {"name": "API customer"}, "items": [{"name": "Support", "price": "220"}], "issue": True,
    }, headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "order-country-1"})
    assert response.status_code == 201 and response.json["state"] == "issued"
    assert response.json["customer"]["country"] == "DE" and response.json["currency"] == "EUR"
    assert not client.get(f'/api/invoices/{response.json["id"]}').json["branding"]["swiss_qr"]


def test_profile_move_clears_qr_for_open_drafts_but_preserves_issued_documents(client):
    assert register(client, "CH").status_code == 302
    client.put("/api/profile", json={
        "address": "Beispielweg 4", "postal_code": "8001", "city": "Zürich",
        "currency": "EUR", "iban": "CH93 0076 2011 6238 5295 7", "branding": {"swiss_qr": True},
    })
    drafts = []
    for _ in range(2):
        doc = client.post("/api/invoices", json={"client_id": uuid4().hex}).json
        url = f'/api/invoices/{doc["id"]}'
        saved = client.put(url, json={
            "version": doc["version"], "items": [{"name": "Support", "price": "150"}],
            "customer": {"name": "Example", "address": "Testweg 8", "postal_code": "10115",
                         "city": "Berlin", "country": "DE"},
        }).json
        assert saved["branding"]["swiss_qr"] and saved["currency"] == "EUR"
        drafts.append((url, {"version": saved["version"]}))
    (issued, first), (pending, second) = drafts
    assert client.post(issued + "/issue", json=first).status_code == 200
    assert not client.put("/api/profile", json={"country": "AT"}).json["branding"]["swiss_qr"]
    assert "qr-slip" in client.post("/api/preview", json=client.get(issued).json).json["html"]
    assert not client.get(pending).json["branding"]["swiss_qr"]
    assert not client.post(pending + "/issue", json=second).json["branding"]["swiss_qr"]
    assert not client.post(issued + "/duplicate", json={}).json["branding"]["swiss_qr"]
    assert not client.put("/api/profile", json={"country": "CH"}).json["branding"]["swiss_qr"]
    assert not client.get(pending).json["branding"]["swiss_qr"]


def test_mobile_signup_and_settings_country_switch(page, live_url):
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(live_url + "/register?lang=en")
    country = page.get_by_label("Company location")
    expect(country.locator("option").first).to_have_text("Switzerland")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    country.select_option("DE")
    page.get_by_label("Your name").fill("Alex")
    page.get_by_label("Business name").fill("Example")
    page.get_by_label("Email address").fill("example@studio.test")
    page.get_by_label("Password").fill("country-test")
    page.locator("[name=accept_terms]").check()
    page.get_by_role("button", name="Create account").click()
    confirm_in_browser(page)
    expect(page).to_have_url(re.compile("/settings$"))
    expect(page.locator(".topbar")).to_contain_text("Invoice setup")
    expect(page.locator('[x-model="record.branding.swiss_qr"]')).to_have_count(0)
    page.get_by_role("link", name="All settings").click()
    location = page.locator('select[x-model="record.country"]')
    expect(location).to_have_value("DE")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    checkbox = page.get_by_label("Include a Swiss QR-bill")
    expect(checkbox).to_have_count(0)
    location.select_option("CH")
    page.locator('a[href="#billing"]').click()
    checkbox.check()
    page.locator('a[href="#business"]').click()
    location.select_option("AT")
    expect(checkbox).to_have_count(0)
    with page.expect_response("**/api/profile") as response:
        page.get_by_role("button", name="Save settings").click()
    assert response.value.json()["country"] == "AT"
    page.goto(live_url + "/invoices/new")
    expect(page.locator(".invoice-document")).to_be_attached()
    expect(page.get_by_label("Include Swiss QR-bill")).to_have_count(0)


def test_guest_sender_switch_removes_and_resets_qr(page, live_url):
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(live_url + "/free?lang=en")
    page.get_by_label("Your business", exact=True).fill("Example")
    page.locator("summary").filter(has_text="Payment details").click()
    checkbox = page.get_by_label("Include Swiss QR-bill")
    checkbox.check()
    for code in ("FR", "CH"):
        page.get_by_role("button", name="From · Address and contact").click()
        dialog = page.get_by_role("dialog")
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        dialog.get_by_label("Country").select_option(code)
        dialog.get_by_role("button", name="Apply changes").click()
        if code == "FR":
            expect(checkbox).to_have_count(0)
    expect(checkbox).to_be_visible()
    expect(checkbox).not_to_be_checked()
