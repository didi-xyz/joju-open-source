"""End-to-end workspace tests against a fresh demo company and real CSRF tokens."""

import re

import pytest
from playwright.sync_api import expect


@pytest.fixture
def workspace(page, live_url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    yield page
    assert not errors, errors


@pytest.mark.parametrize("width", [390, 1440])
def test_workspace_lists_and_filters(workspace, live_url, width):
    page = workspace
    page.set_viewport_size({"width": width, "height": 880})
    for path, expected in [
        ("dashboard", "Recent invoices"), ("customers", "Nordlicht AG"),
        ("customers/1", "Payment history"), ("products", "Brand identity design"),
        ("payments", "INV-1044"), ("quotes", "QUO-0001"),
        ("settings", "Company name"), ("invoices/4", "Record payment"),
        ("invoices", "INV-1048"),
    ]:
        page.goto(live_url + "/" + path)
        expect(page.locator(".mg")).to_contain_text(expected)
        expect(page.locator(".mg")).to_be_visible()
        assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth"), path
    page.locator(".mg-currency").select_option("EUR")
    expect(page.locator(".mg-stat.outstanding")).to_contain_text("EUR 1,448.54")
    page.get_by_label("Filter by status").select_option("overdue")
    expect(page.locator("tbody tr")).to_have_count(1)
    page.get_by_label("Filter by status").select_option("")
    page.get_by_label("Search invoices").fill("Alpine")
    expect(page.locator("tbody tr")).to_have_count(2)
    page.get_by_label("Sort by").select_option("number:asc")
    expect(page.locator("tbody tr").first).to_contain_text("INV-1041")
    page.get_by_role("link", name="INV-1041", exact=True).click()
    expect(page.locator(".invoice-document")).to_be_visible()


def test_customer_and_product_changes(workspace, live_url):
    page = workspace
    page.goto(live_url + "/customers")
    page.get_by_role("button", name="New customer").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Company or full name").fill("Orchid Garden")
    dialog.get_by_label("Email").fill("hello@orchid.test")
    dialog.get_by_label("Currency").select_option("EUR")
    dialog.get_by_role("button", name="Save customer").click()
    page.get_by_role("link", name="Orchid Garden").click()
    expect(page.locator(".mg-contact")).to_contain_text("EUR")
    page.get_by_role("button", name="Edit customer").click()
    dialog.get_by_label("City").fill("Genève")
    dialog.get_by_role("button", name="Save customer").click()
    expect(page.locator(".mg-contact")).to_contain_text("Genève")
    page.goto(live_url + "/products")
    page.get_by_role("button", name="New item").click()
    dialog.get_by_label("Product or service name").fill("Calligraphy")
    dialog.get_by_label("Unit price").fill("59,85")
    dialog.get_by_label("Tax (%)").fill("2.6")
    dialog.get_by_role("button", name="Save item").click()
    row = page.locator("tbody tr").filter(has_text="Calligraphy")
    expect(row).to_contain_text("59.85")
    page.reload()
    row.get_by_role("button", name="Archive Calligraphy").click()
    dialog.get_by_role("button", name="Archive").click()
    expect(row).to_have_count(0)
    page.get_by_role("button", name="Archive", exact=True).click()
    expect(row.get_by_role("button", name="Restore")).to_be_visible()
    page.reload()
    row.get_by_role("button", name="Restore").click()
    expect(row).to_have_count(0)
    page.get_by_role("button", name="Active", exact=True).click()
    expect(row).to_contain_text("59.85")


def test_settings_branding_tax_and_language(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/settings")
    page.get_by_role("link", name="Invoicing").click()
    page.get_by_label("IBAN").fill("CH93 0076 2011 6238 5295 7")
    page.get_by_label("Payment terms (days)").fill("14")
    page.get_by_role("link", name="Branding").click()
    page.get_by_label("Template").select_option("classic")
    page.get_by_role("button", name="#137a71").click()
    page.get_by_role("button", name="Save settings").click()
    expect(page.locator("#notifications")).to_contain_text("Settings saved")
    page.reload()
    expect(page.get_by_label("Hex color")).to_have_value("#137a71")
    expect(page.get_by_label("Template")).to_have_value("classic")
    page.get_by_role("link", name="Invoicing").click()
    expect(page.get_by_label("Payment terms (days)")).to_have_value("14")
    page.get_by_role("link", name="Tax rates").click()
    page.get_by_label("Rate name").fill("Test rate")
    page.get_by_label("Rate (%)").fill("3,5")
    page.get_by_role("button", name="Add rate").click()
    page.get_by_role("button", name="Remove Test rate").click()
    expect(page.locator(".mg")).not_to_contain_text("Test rate")
    page.get_by_role("link", name="Business profile").click()
    page.get_by_label("Language").select_option("de")
    page.get_by_role("button", name="Save settings").click()
    expect(page.locator(".topbar")).to_contain_text("Einstellungen")


def test_company_rate_and_item_opt_out_on_mobile(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/settings#taxes")
    standard = page.get_by_role("checkbox", name="VAT 8.1%")
    standard.check()
    expect(page.locator("#notifications")).to_contain_text("Settings saved")
    page.reload()
    expect(standard).to_be_checked()
    page.goto(live_url + "/products")
    page.get_by_role("button", name="New item").click()
    dialog = page.get_by_role("dialog")
    rate = dialog.get_by_label("Tax (%)")
    use_default = dialog.get_by_label("Use company rate")
    expect(rate).to_have_value("8.1")
    expect(use_default).to_be_checked()
    use_default.uncheck()
    expect(rate).to_have_value("0")
    rate.fill("2.6")
    expect(use_default).not_to_be_checked()
    use_default.check()
    expect(rate).to_have_value("8.1")
    page.goto(live_url + "/quotes/new")
    page.get_by_role("button", name="Add item").click()
    page.get_by_role("button", name="Item options 1").click()
    expect(page.get_by_label("Tax %", exact=True)).to_have_value("8.1")
    page.get_by_label("Tax %", exact=True).fill("0")
    page.get_by_role("button", name="Save to catalog").click()
    expect(dialog.get_by_label("Tax %", exact=True)).to_have_value("0")
    dialog.get_by_label("Use company rate").check()
    expect(dialog.get_by_label("Tax %", exact=True)).to_have_value("8.1")


def test_share_and_partial_payment(workspace, live_url):
    page = workspace
    page.goto(live_url + "/invoices/7")
    dialog = page.get_by_role("dialog")
    page.get_by_role("button", name="Share link").click()
    dialog.get_by_role("button", name="Create link").click()
    expect(dialog.get_by_role("textbox")).to_have_value(re.compile(".+/shared/.+"))
    dialog.get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Revoke link").click()
    dialog.get_by_role("button", name="Revoke link").click()
    expect(dialog).not_to_be_visible()
    page.get_by_role("button", name="Record payment").click()
    dialog.get_by_label("Amount").fill("100.21")
    dialog.get_by_role("button", name="Record payment").click()
    expect(page.locator(".mg-head")).to_contain_text("Partially paid")
    expect(page.locator(".mg-balance")).to_contain_text("2,494.19")
    confirmation = page.get_by_role("link", name="Payment receipt", exact=True)
    expect(confirmation).to_be_visible()
    expect(confirmation).to_have_attribute("href", re.compile(r"/payments/\d+/receipt"))
    page.reload()
    expect(page.locator(".mg-balance")).to_contain_text("2,494.19")


def test_cancel_and_correct_issued_documents(workspace, live_url):
    page = workspace
    dialog = page.get_by_role("dialog")
    page.goto(live_url + "/invoices/7")
    page.get_by_role("button", name="Cancel invoice").click()
    dialog.get_by_label("Reason").fill("Duplicate order")
    dialog.get_by_role("button", name="Confirm cancellation").click()
    expect(page.locator(".mg-head")).to_contain_text("Cancelled")
    expect(page.locator(".mg-timeline")).to_contain_text("Duplicate order")
    page.goto(live_url + "/invoices/5")
    page.get_by_role("button", name="Create correction").click()
    dialog.get_by_label("Reason").fill("Updated scope")
    dialog.get_by_role("button", name="Create correction").click()
    page.wait_for_url("**/invoices/*/edit")
    page.goto(live_url + "/invoices/5")
    expect(page.locator(".mg-timeline")).to_contain_text("Updated scope")
    expect(page.get_by_role("link", name="Open correction")).to_be_visible()
