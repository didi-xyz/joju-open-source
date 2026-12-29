"""Language selection, regional document snapshots and decimal precision."""

from joju_mailbox import verified_post, confirm_in_browser
from io import BytesIO
import re

from playwright.sync_api import expect
from pypdf import PdfReader
import pytest

from app import create_app
from app.extensions import db
from app.finance import calculate
from app.i18n import DATE_FORMATS, LANGUAGES, format_date, format_decimal, request_language


@pytest.fixture
def account():
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False, "SECRET_KEY": "locale-tests",
    })
    with app.app_context():
        db.create_all()
    return app.test_client()


def test_language_priority_and_swiss_defaults(account):
    for path, headers, expected in [
        ("/login", "fr-CH,de;q=0.4", "fr"),
        ("/login", "es-ES,it-CH;q=0.9", "it"),
        ("/login?lang=de", "fr-FR", "de"),
        ("/login?lang=xx", "zh", "en"),
    ]:
        with account.application.test_request_context(path, headers={"Accept-Language": headers}):
            assert request_language() == expected
    assert format_date("2026-01-31") == "31.01.2026"
    assert {format_date("2026-01-31", p) for p in DATE_FORMATS} == {
        "31.01.2026", "31/01/2026", "01/31/2026", "2026-01-31",
    }
    assert calculate({"currency": "ISK", "items": [{"price": "11.50"}]})["total"] == "12"


@pytest.mark.parametrize("language,invoice,quote,receipt,method", [
    ("fr", "Facture", "Devis", "Reçu", "Virement bancaire"),
    ("it", "Fattura", "Preventivo", "Ricevuta", "Bonifico bancario"),
])
def test_invoice_and_receipt_keep_language_and_dates(account, language, invoice, quote, receipt, method):
    response = verified_post(account, "/register?lang=" + language, data={
        "email": "a@joju.test", "name": "Anna", "company": "Alpi", "password": "locale-test-pass",
    })
    assert response.status_code == 302
    profile = account.get("/api/profile").json
    assert (profile["currency"], profile["language"], profile["date_format"]) == ("CHF", language, "dd.mm.yyyy")
    assert profile["branding"]["template"] == "swiss"
    for bad in ({"date_format": "%c"}, {"language": "xx"}, {"currency": "UNK"}):
        assert account.put("/api/profile", json=bad).status_code == 422
    profile = account.put("/api/profile", json={"date_format": "dd/mm/yyyy", "currency": "PLN"}).json
    assert profile["language"] == language
    assert account.post("/api/invoices", json={"kind": "quote", "client_id": "test-quote"}).json["title"] == quote
    draft = account.post("/api/invoices", json={"client_id": "test-invoice"}).json
    assert (draft["currency"], draft["title"], draft["date_format"]) == ("PLN", invoice, "dd/mm/yyyy")
    path = "/api/invoices/" + str(draft["id"])
    draft = account.put(path, json={
        "version": draft["version"], "issue_date": "2024-12-31", "due_date": "2025-01-31",
        "customer": {"name": "Alpen AG"}, "items": [{"name": "Logo", "price": "11.60"}],
    }).json
    preview = account.post("/api/preview", json=draft).json["html"]
    assert invoice in preview and "31/12/2024" in preview
    assert account.post(path + "/issue", json={"version": draft["version"]}).status_code == 200
    payment = account.post(path + "/payments", json={"date": "2025-01-30", "amount": "11.60"}).json["payments"][0]
    account.put("/api/profile", json={"language": "de", "date_format": "yyyy-mm-dd"})
    for url, title, expected in [
        (f"/invoices/{draft['id']}/pdf", invoice, "31/12/2024"),
        (f"/payments/{payment['id']}/receipt", receipt, "30/01/2025"),
    ]:
        text = PdfReader(BytesIO(account.get(url).data)).pages[0].extract_text()
        assert title in text and expected in text
    assert method in text


@pytest.mark.parametrize("code,headline,company,save", [
    ("fr", "Paramètres", "Raison sociale", "Enregistrer"),
    ("it", "Impostazioni", "Ragione sociale", "Salva"),
])
def test_mobile_account_language_selection(page, live_url, code, headline, company, save):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/register?lang=en")
    selector = page.locator('select[name="lang"]')
    expect(selector.locator("option")).to_have_count(len(LANGUAGES))
    selector.select_option(code)
    page.wait_for_url(re.compile("lang=" + code))
    page.locator("[name=name]").fill("Alice")
    page.locator("[name=company]").fill("Nord Est")
    page.locator("[name=email]").fill(code + "@alpi.test")
    page.locator("[name=password]").fill("local-test-pass")
    page.locator("[name=accept_terms]").check()
    page.locator("form .primary").click()
    confirm_in_browser(page)
    expect(page.get_by_label(company)).to_have_value("Nord Est")
    page.locator("a.mg-setup-more").click()
    expect(page.locator(".topbar")).to_contain_text(headline)
    expect(page.get_by_label(company)).to_have_value("Nord Est")
    page.locator('select[x-model="record.currency"]').select_option("DKK")
    page.locator('select[x-model="record.date_format"]').select_option("yyyy-mm-dd")
    with page.expect_response(lambda r: r.url.endswith("/api/profile") and r.request.method == "PUT") as saved:
        page.get_by_role("button", name=save, exact=True).click()
    assert saved.value.ok
    expect(page.locator("html")).to_have_attribute("data-date-format", "yyyy-mm-dd")
    expect(page.locator('select[x-model="record.currency"]')).to_have_value("DKK")
    assert page.request.get(live_url + "/api/profile").json()["currency"] == "DKK"
    assert page.evaluate("formatDate('2026-12-31')") == "2026-12-31"
    assert page.evaluate("formatAmount('4186.54', 'CHF')") == format_decimal("4186.54", "CHF", code)
    assert page.locator(".main-scroll").evaluate("e => e.scrollWidth <= e.clientWidth")
    assert not errors
