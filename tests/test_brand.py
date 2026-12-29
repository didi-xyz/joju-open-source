"""joju branding, public metadata, and draft compatibility across the rename."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import expect


def test_logo_kit_and_site_icons():
    assets = Path(__file__).resolve().parents[1] / "app" / "static" / "brand"
    with ZipFile(assets / "joju-brand.zip") as kit:
        assert kit.testzip() is None
        for name, size in (
            ("favicon-32.png", (32, 32)), ("apple-touch-icon.png", (180, 180)),
            ("share.png", (1200, 630)), ("joju.png", (1680, 832)),
        ):
            assert kit.read(name) == (assets / name).read_bytes()
            with Image.open(assets / name) as image:
                assert image.size == size
        for name in ("joju", "joju-light", "joju-black", "joju-white", "joju-icon"):
            assert b"<svg" in kit.read(name + ".svg")
            with Image.open(BytesIO(kit.read(name + ".png"))) as image:
                assert image.getchannel("A").getextrema() == (0, 255)


def test_product_identity_is_separate_from_invoice(page, hosted_origin, live_url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    page.goto(live_url + "/?lang=en")
    expect(page).to_have_title("Invoices, quotes and expenses for SMEs and freelancers · billing.example.org")
    expect(page.locator('meta[property="og:title"]')).to_have_attribute("content", page.title())
    expect(page.locator('link[rel="canonical"]')).to_have_attribute("href", "https://billing.example.org/en/")
    page.get_by_role("link", name="Create a free invoice").click()
    page.wait_for_url("**/free?lang=en")
    for lang in ("de", "fr", "it", "en"):
        page.locator(".site-lang select").select_option(lang)
        expect(page.locator('link[rel="canonical"]')).to_have_attribute("href", "https://billing.example.org/free?lang=" + lang)
        expect(page.locator('meta[property="og:title"]')).to_have_attribute("content", page.title())
        expect(page.get_by_role("img", name="joju")).to_be_visible()
        expect(page.locator(".invoice-document")).to_be_attached()
    page.goto(live_url + "/login?lang=de")
    expect(page.locator(".alternate")).to_contain_text("Neu bei joju?")
    expect(page).to_have_title("Anmelden · billing.example.org")
    page.locator(".alternate a").click()
    expect(page.locator("input[name=company]")).to_be_visible()
    expect(page.get_by_role("link", name="joju", exact=True)).to_be_visible()
    page.goto(live_url + "/login?lang=en")
    page.get_by_role("button", name="Explore demo workspace").click()
    expect(page).to_have_title("Edit invoice · billing.example.org")
    brand = page.locator(".invoice-document .doc-brand")
    expect(brand.locator("img")).to_be_visible()
    expect(brand.locator("img + .doc-business-name")).to_have_text("Forma Studio")
    expect(page.locator(".invoice-document")).not_to_contain_text("joju")
    expect(page.locator('meta[property="og:url"]')).to_have_count(0)
    expect(page.locator(".wordmark img")).to_have_attribute("alt", "joju")
    assert not errors


def test_recover_draft_saved_under_previous_name(page, live_url):
    page.set_default_timeout(6000)
    page.goto(live_url + "/login?lang=en")
    page.get_by_role("button", name="Explore demo workspace").click()
    expect(page.locator(".invoice-document")).to_contain_text("Nordlicht AG")
    page.route("**/api/invoices/8", lambda route: route.abort("failed"))
    page.get_by_label("Quantity 1").fill("13")
    expect(page.locator(".save-state.error")).to_be_visible()
    page.evaluate("""() => {
        const key = Object.keys(localStorage).find(key => key.startsWith("joju:unsaved:"))
        localStorage.setItem(key.replace(/^joju:/, "folio:"), localStorage.getItem(key))
        localStorage.removeItem(key)
    }""")
    edit_url = page.url
    new_tab = page.context.new_page()
    page.close()
    new_tab.on("dialog", lambda dialog: dialog.accept())
    new_tab.goto(edit_url)
    expect(new_tab.get_by_label("Quantity 1")).to_have_value("13")
    expect(new_tab.locator(".save-state.saved")).to_be_visible()
    assert new_tab.evaluate("Object.keys(localStorage).filter(k => k.includes(':unsaved:'))") == []
    new_tab.reload()
    expect(new_tab.get_by_label("Quantity 1")).to_have_value("13")
