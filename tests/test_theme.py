"""The display preference is local to the browser and never affects invoice paper."""
from playwright.sync_api import expect


def test_theme_follows_device_until_explicit_choice(page, live_url):
    page.emulate_media(color_scheme="dark")
    page.goto(live_url + "/?lang=en")
    html = page.locator("html")
    expect(html).to_have_attribute("data-theme", "dark")
    expect(page.locator("body")).to_have_css("background-color", "rgb(15, 29, 28)")
    expect(page.locator(".workspace-tour")).to_be_visible()
    expect(page.locator(".invoice-scene")).to_be_visible()
    assert page.evaluate("localStorage.length") == 0
    page.emulate_media(color_scheme="light")
    expect(html).to_have_attribute("data-theme", "light")
    expect(page.locator("body")).to_have_css("background-color", "rgb(248, 248, 245)")
    page.get_by_role("button", name="Use dark mode").click()
    page.locator(".start-free").click()
    expect(html).to_have_attribute("data-theme", "dark")
    expect(page.locator(".invoice-document").first).to_have_css("background-color", "rgb(255, 255, 255)")
    page.locator(".site-lang select").select_option("de")
    page.get_by_role("button", name="Hellen Modus aktivieren").click()
    expect(html).to_have_attribute("data-theme", "light")
    page.emulate_media(color_scheme="dark")
    page.reload()
    expect(html).to_have_attribute("data-theme", "light")
    assert page.evaluate("Object.keys(localStorage)") == ["joju:theme"]


def test_mobile_workspace_theme_and_public_auth(page, live_url):
    page.set_viewport_size({"width": 320, "height": 740})
    page.emulate_media(color_scheme="light")
    page.goto(live_url + "/login?lang=en")
    page.get_by_role("button", name="Use dark mode").click()
    page.get_by_role("button", name="Explore demo workspace").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.locator(".invoice-document").first).to_be_attached()
    assert page.evaluate("document.querySelector('.mast-end').getBoundingClientRect().right <= innerWidth")
    page.get_by_role("button", name="Use light mode").click()
    page.goto(live_url + "/receipts")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    expect(page.get_by_role("button", name="Use dark mode")).to_be_in_viewport()
