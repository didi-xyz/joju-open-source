"""Account setup, recovery from network failures, and quote conversion."""
import re

from playwright.sync_api import expect
from joju_mailbox import confirm_in_browser


def test_signup_localization_and_clean_sign_in(page, live_url):
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(live_url + "/login?lang=de")
    page.get_by_role("link", name="Konto erstellen").click()
    page.get_by_label("Dein Name").fill("Anna Muster")
    page.get_by_label("Firmenname").fill("Studio Luzern")
    page.get_by_label("E-Mail-Adresse").fill("anna@luzern.test")
    page.get_by_label("Passwort").fill("local-test-pass")
    page.locator("[name=accept_terms]").check()
    page.get_by_role("button", name="Konto erstellen").click()
    expect(page.get_by_role("heading", name="Prüfe deine E-Mails")).to_be_visible()
    assert page.request.get(live_url + "/api/profile").status == 401
    confirm_in_browser(page)
    expect(page.locator(".topbar")).to_contain_text("Rechnung einrichten")
    page.get_by_role("link", name="Alle Einstellungen").click()
    expect(page.locator(".topbar")).to_contain_text("Einstellungen")
    expect(page.locator(".mg")).to_contain_text("Firmenname")
    page.get_by_role("button", name="Konto · Anna Muster").click()
    expect(page.locator("#nav-account-links")).to_contain_text("Studio Luzern")
    page.get_by_role("button", name="Abmelden").click()
    page.locator('[name=email]').fill("anna@luzern.test")
    page.locator('[name=password]').fill("local-test-pass")
    page.get_by_role("button", name="Sign in").click()
    expect(page.locator(".mg")).to_contain_text("Willkommen, Anna")
    assert page.request.get(live_url+"/api/invoices").json() == []
    page.locator(".new-invoice").click()
    expect(page.locator(".invoice-document")).to_contain_text("Rechnung")
    expect(page.locator(".invoice-document")).to_contain_text("Studio Luzern")
    assert not errors, errors


def test_offline_retry_and_quote_conversion(page, live_url):
    page.set_default_timeout(6000)
    page.goto(live_url)
    page.get_by_role("button", name="Explore demo workspace").click()
    expect(page.locator(".invoice-document")).to_contain_text("Nordlicht AG")
    page.route("**/api/invoices/8", lambda route: route.abort("failed"))
    page.get_by_label("Quantity 1").fill("5")
    expect(page.locator(".save-state.error")).to_be_visible()
    page.unroute("**/api/invoices/8")
    page.get_by_role("button", name="Retry").click()
    expect(page.locator(".save-state.saved")).to_be_visible()
    page.reload()
    expect(page.get_by_label("Quantity 1")).to_have_value("5")
    page.goto(live_url + "/quotes")
    page.get_by_role("link", name="QUO-0001", exact=True).click()
    page.get_by_role("button", name="Create invoice").click()
    expect(page).to_have_url(re.compile("/invoices/[0-9]+/edit"))
    expect(page.locator(".invoice-document")).to_contain_text("Kern & Partner")
    expect(page.locator(".invoice-document")).to_contain_text("Invoice")
    expect(page.locator(".line-entry")).to_have_count(2)


def test_qr_and_brand_defaults_leave_source_unchanged(page, live_url):
    page.goto(live_url)
    page.get_by_role("button", name="Explore demo workspace").click()
    page.get_by_role("button", name="Design", exact=True).click()
    page.get_by_label("Logo", exact=True).set_input_files("app/static/forma.png")
    expect(page.locator(".design img")).to_have_attribute("src", re.compile(r"/api/logos/\d+"))
    page.get_by_role("button", name="Classic").click()
    page.get_by_role("button", name="Save design and logo as defaults").click()
    expect(page.locator("#notifications")).to_contain_text("Default design saved")
    page.get_by_role("button", name="Details", exact=True).click()
    page.locator("summary").filter(has_text="Payment details").click()
    page.get_by_label("Include Swiss QR-bill").check()
    expect(page.locator(".invoice-document .qr-slip")).to_be_visible()
    page.locator(".new-invoice").click()
    expect(page.locator(".invoice-document.doc-classic")).to_be_visible()
    issued = page.request.get(live_url+"/api/invoices/7").json()
    assert issued["branding"]["template"] == "modern"
    assert issued["business"]["logo"] == "/static/forma.png"
