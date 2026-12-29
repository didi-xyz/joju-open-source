"""The workspace header, overflow links and company profile at real browser widths."""
from playwright.sync_api import expect
import pytest


@pytest.mark.parametrize("language,label", [("en", "More"), ("de", "Mehr"), ("fr", "Plus"), ("it", "Altro")])
def test_tabs_fit_and_more_is_keyboard_accessible(page, live_url, language, label):
    page.goto(live_url + "/?lang=" + language)
    page.locator("form.try-demo button").first.click()
    page.wait_for_url("**/dashboard")
    page.evaluate("document.fonts.ready")
    page.set_viewport_size({"width": 320, "height": 680})
    expect(page.locator(".demo-strip .mobile-demo")).to_be_in_viewport(ratio=1)
    expect(page.locator(".new-invoice .compact-action")).to_be_in_viewport(ratio=1)
    expect(page.locator(".settings-nav")).to_be_in_viewport(ratio=1)
    amount = page.locator(".mg-dashboard .mg-stat.overdue strong")
    expect(amount).to_be_visible()
    assert amount.evaluate("el => el.offsetHeight <= Math.ceil(parseFloat(getComputedStyle(el).lineHeight))")
    mobile_more = page.locator(".phone-links button")
    mobile_more.click()
    expect(page.locator("#workspace-menu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(mobile_more).to_be_focused()
    nav = page.locator(".main-links")
    more = nav.get_by_role("button", name=label, exact=True)
    panel = nav.locator("#nav-more-links")
    paths = {"/dashboard", "/invoices", "/quotes", "/payments", "/receipts", "/expenses",
             "/payroll", "/customers", "/statistics", "/projects", "/products"}
    for width in (1536, 801, 1024, 1280):
        page.set_viewport_size({"width": width, "height": 720})
        page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        expect(more).to_be_in_viewport()
        expect(page.locator(".settings-nav")).to_be_in_viewport()
        visible = nav.locator(":scope > a:visible")
        assert visible.count() >= (9 if width >= 1280 else 3)
        last = visible.last.bounding_box()
        rect = more.bounding_box()
        assert 0 < rect["x"] - (last["x"] + last["width"]) < 32
        assert rect["x"] + rect["width"] < page.locator(".mast-end").bounding_box()["x"]
        more.focus()
        page.keyboard.press("Enter")
        expect(more).to_have_attribute("aria-expanded", "true")
        expect(panel).to_be_in_viewport(ratio=1)
        links = nav.locator("a:visible").evaluate_all("els => els.map(a => a.pathname)")
        assert all(links.count(path) == 1 for path in paths)
        page.keyboard.press("Tab")
        expect(panel.locator("a:visible").first).to_be_focused()
        page.keyboard.press("Escape")
        expect(more).to_be_focused()
        expect(panel).to_be_hidden()
    more.click()
    page.locator(".topbar h1").click()
    expect(panel).to_be_hidden()
    more.click()
    panel.locator('a[href="/projects"]').click()
    page.wait_for_url("**/projects")
    more.click()
    expect(panel.locator("a[aria-current]")).to_have_attribute("href", "/projects")
    page.locator(".nav-account > button").click()
    expect(panel).to_be_hidden()
    expect(page.locator("#nav-account-links form button")).to_be_visible()
    expect(page.locator("#nav-account-links .change-company")).to_have_count(0)


def test_company_fields_survive_save_and_payroll_tracks_country(page, live_url):
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.locator(".settings-nav").click()
    page.wait_for_url("**/settings")
    expect(page.locator(".mg-settings .mg-tabs a")).to_have_count(5)
    expect(page.locator(".mg-admin-settings a")).to_have_count(4)
    fields = {"website": "studio.example", "registration": "Test 123", "tax_id": "VAT 456",
              "address": "Musterstrasse 3\nStudio 2"}
    for key, value in fields.items():
        field = page.locator(f'[x-model="record.{key}"]')
        expect(field).to_be_visible()
        field.fill(value)
    street = page.locator('textarea[x-model="record.address"]')
    assert street.evaluate("el => el.scrollHeight <= el.clientHeight")
    payroll = page.locator('.main-links > a[href="/payroll"]')
    expect(payroll).to_be_visible()
    for country in ("AT", "CH"):
        page.locator('select[x-model="record.country"]').select_option(country)
        with page.expect_navigation():
            page.get_by_role("button", name="Save settings").click()
        expect(payroll).to_have_count(int(country == "CH"))
        for key, value in fields.items():
            expect(page.locator(f'[x-model="record.{key}"]')).to_have_value(value)
    page.set_viewport_size({"width": 360, "height": 740})
    assert page.locator(".mg-admin-settings").evaluate(
        "nav => new Set([...nav.children].map(a => a.offsetTop)).size === 2"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator(".phone-links button")).to_be_visible()
