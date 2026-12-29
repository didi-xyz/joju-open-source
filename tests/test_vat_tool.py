"""Swiss VAT calculator, including the worked example available without JavaScript."""

from playwright.sync_api import expect
import pytest

from app import create_app


@pytest.mark.parametrize("lang, heading, reduced", [
    ("en", "Swiss VAT calculator", "Reduced"),
    ("de", "MWST-Rechner Schweiz", "Reduziert"),
    ("fr", "Calculateur de TVA suisse", "Réduit"),
    ("it", "Calcolatore IVA svizzera", "Ridotta"),
])
def test_public_vat_tool(lang, heading, reduced):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False})
    response = app.test_client().get(f"/vat-calculator?lang={lang}")
    assert response.status_code == 200
    content = response.get_data(as_text=True).split("<main", 1)[1].split("</main>", 1)[0]
    separator = "," if lang == "fr" else "."
    assert heading in content and reduced in content
    assert f"CHF 64{separator}80" in content and f"CHF 864{separator}80" in content
    for url in (f"/free?lang={lang}", f"/qr-invoice?lang={lang}", "https://www.estv.admin.ch/en/vat-rates-switzerland"):
        assert f'href="{url}"' in content


def test_vat_live_calculations_stay_local(page, live_url):
    page.goto(f"{live_url}/vat-calculator?lang=de")
    amount = page.locator("#vat-amount")
    tax = page.locator("#vat-tax")
    result = page.locator("#vat-result")
    expect(result).to_have_text("CHF 864.80")
    page.context.set_offline(True)
    for price in ["CHF 1’000,00", "1'000.00", "1 000", "1.000,00", "1,000.00", "1 000,00 CHF"]:
        amount.fill(price)
        expect(result).to_have_text("CHF 1’081.00")
    amount.fill("5")
    expect(tax).to_have_text("CHF 0.41")
    expect(result).to_have_text("CHF 5.41")

    page.locator('[name=vat-mode][value=gross]').check()
    expect(page.locator("#vat-result-label")).to_have_text("Nettobetrag")
    for rate, gross, expected in [("81", "108.10", "8.10"), ("26", "102.60", "2.60"), ("38", "103.80", "3.80")]:
        page.locator(f'[name=vat-rate][value="{rate}"]').check()
        amount.fill(gross)
        expect(tax).to_have_text(f"CHF {expected}")
        expect(result).to_have_text("CHF 100.00")


def test_mobile_vat_input_validation(page, live_url):
    page.set_viewport_size({"width": 320, "height": 800})
    page.emulate_media(color_scheme="dark")
    page.goto(f"{live_url}/vat-calculator?lang=fr")
    amount = page.locator("#vat-amount")
    result = page.locator("#vat-result")
    for invalid in ["-1", "1.2345", "1'02", "1e5", "1,2,3", "1.000"]:
        amount.fill(invalid)
        expect(page.locator("#vat-error")).to_be_visible()
        expect(result).to_have_text("—")
    amount.fill("1 250,50")
    expect(page.locator("#vat-error")).to_be_hidden()
    expect(result).to_have_text("CHF 1 351,79")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
