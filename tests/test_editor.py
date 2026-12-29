"""Playwright checks of real forms, CSRF, draft races and downloaded output."""
import re
from time import perf_counter

import pytest
from playwright.sync_api import expect
from pypdf import PdfReader


def login(page, url):
    page.set_default_timeout(6000)
    page.goto(url)
    page.get_by_role("button", name="Explore demo workspace").click()
    expect(page.locator(".line-entry")).to_have_count(3)
    expect(page.locator(".invoice-document")).to_contain_text("Nordlicht AG")


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def saved(page):
    expect(page.locator(".save-state")).to_have_class(re.compile(r"\bsaved\b"))


def open_new(page, url):
    page.goto(url + "/invoices/new")
    expect(page.get_by_role("combobox", name="Search customers")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/invoices/\d+/edit$"))


def no_overflow(page):
    for selector in ("body", ".topbar", ".edit-body"):
        assert page.locator(selector).evaluate("n=>n.scrollWidth <= n.clientWidth + 1"), selector


def test_mobile_sender_and_regional_draft(page, live_url):
    page.set_viewport_size({"width": 360, "height": 770})
    login(page, live_url)
    sender = page.locator(".phone-sender")
    expect(sender).to_be_visible()
    expect(sender).to_contain_text("Saved")
    sender.get_by_role("button").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Company or name").fill("Lago Design")
    button(dialog, "Apply changes").click()
    formats = page.locator(".formats select")
    formats.first.select_option("fr")
    formats.nth(1).select_option("EUR")
    formats.last.select_option("dd/mm/yyyy")
    page.get_by_label("Issue date", exact=True).fill("2026-07-01")
    button(page, "Preview").click()
    doc = page.locator(".invoice-document")
    expect(doc).to_contain_text("01/07/2026")
    saved(page)
    page.reload()
    expect(sender).to_contain_text("Lago Design")
    expect(formats.first).to_have_value("fr")
    expect(formats.nth(1)).to_have_value("EUR")
    expect(formats.last).to_have_value("dd/mm/yyyy")
    button(page, "Preview").click()
    expect(doc).to_contain_text("Facture")
    expect(doc).to_contain_text("01/07/2026")
    expect(doc.locator(".doc-brand img")).to_be_visible()
    expect(doc.locator(".doc-brand img + .doc-business-name")).to_have_text("Lago Design")
    no_overflow(page)


@pytest.mark.parametrize("width,height", [(1440, 950), (390, 844)])
def test_full_invoice_flow(page, live_url, width, height):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": width, "height": height})
    login(page, live_url)
    no_overflow(page)
    started = perf_counter()
    open_new(page, live_url)
    customer = page.get_by_role("combobox", name="Search customers")
    customer.fill("lind")
    page.get_by_role("option", name=re.compile("Atelier Linden")).click()
    button(page, "Add item").click()
    field = page.get_by_label("Item name 1")
    field.fill("photo")
    expect(page.locator(".line-entry [role=option]")).to_have_count(1)
    field.press("ArrowDown")
    field.press("Enter")
    page.get_by_label("Quantity 1").fill("2")
    expect(page.locator(".sum-total")).to_contain_text("CHF 1,470.16")
    if width < 896:
        button(page, "Preview").click()
    expect(page.locator(".invoice-document")).to_contain_text("Atelier Linden")
    expect(page.locator(".invoice-document")).to_contain_text("1,470.16")
    with page.expect_download(timeout=15000) as pending:
        button(page, "Download PDF").click()
    download = pending.value
    text = PdfReader(download.path()).pages[0].extract_text()
    print(f"Saved records to downloaded PDF at {width}px in {perf_counter() - started:.2f}s")
    assert "Atelier Linden" in text and "1,470.16" in text
    saved(page)
    edit_url = page.url
    page.reload()
    expect(field).to_have_value("Photography")
    expect(page.get_by_label("Quantity 1")).to_have_value("2")
    no_overflow(page)
    button(page, "Finalize").click()
    button(page.locator("dialog"), "Finalize").click()
    expect(page).to_have_url(edit_url.removesuffix("/edit"))
    expect(page.locator(".invoice-document")).to_contain_text("Photography")
    button(page, "Duplicate").click()
    expect(page).to_have_url(re.compile(r"/invoices/\d+/edit$"))
    assert page.url != edit_url
    expect(field).to_have_value("Photography")
    expect(page.locator(".customer-main")).to_contain_text("Atelier Linden")
    assert not errors, errors


def test_inline_creation_and_catalog_snapshots(page, live_url):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    login(page, live_url)
    open_new(page, live_url)
    button(page, "New customer").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Company or name").fill("Fluss Studio")
    dialog.get_by_label("Email").fill("owner@fluss.test")
    dialog.get_by_text("Contact, tax ID & payment terms").click()
    dialog.get_by_label("Payment terms").fill("14")
    dialog.get_by_label("Currency").select_option("EUR")
    button(dialog, "Save and use").click()
    expect(page.locator(".customer-main")).to_contain_text("Fluss Studio")
    button(page, "Add item").click()
    page.get_by_label("Item name 1").fill("Translation")
    page.locator(".line-entry .create-row").click()
    expect(dialog.get_by_label("Product or service")).to_have_value("Translation")
    dialog.get_by_label("Unit price").fill("51,25")
    dialog.get_by_label("Tax %").fill("8.1")
    button(dialog, "Save and use").click()
    expect(page.locator(".sum-total")).to_contain_text("EUR 55.40")
    page.get_by_label("Unit price 1").fill("70")
    button(page, "Item options 1").click()
    button(page, "Duplicate item").click()
    page.get_by_label("Item name 2").fill("Review")
    page.get_by_label("Quantity 2").fill("3")
    button(page, "Item options 2").click()
    button(page, "Move up").click()
    expect(page.get_by_label("Item name 1")).to_have_value("Review")
    button(page, "Delete item 1").click()
    expect(page.get_by_label("Item name 1")).to_have_value("Translation")
    expect(page.locator(".sum-total")).to_contain_text("EUR 75.67")
    saved(page)
    products = page.request.get(live_url+"/api/products?q=translation").json()
    assert len(products) == 1 and products[0]["price"] == "51.25"
    customers = page.request.get(live_url+"/api/customers?q=fluss").json()
    assert len(customers) == 1 and customers[0]["terms"] == 14
    page.reload()
    expect(page.get_by_label("Unit price 1")).to_have_value("70")
    assert not errors, errors


def test_changes_survive_refresh_and_stale_tab_is_blocked(page, live_url):
    login(page, live_url)
    second = page.context.new_page()
    second.goto(page.url)
    expect(second.locator(".invoice-document")).to_contain_text("Nordlicht AG")
    with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/api/invoices/8")) as saved_request:
        page.get_by_label("Quantity 1").fill("4")
    assert saved_request.value.ok
    saved(page)
    second.get_by_label("Quantity 1").fill("8")
    expect(second.locator(".save-state.error")).to_contain_text("Unable to save")
    expect(second.locator(".editor-error")).to_contain_text("another session")
    button(second, "Save as new draft").click()
    expect(second).not_to_have_url(page.url)
    expect(second.get_by_label("Quantity 1")).to_have_value("8")
    page.reload()
    expect(page.get_by_label("Quantity 1")).to_have_value("4")
    second.close()


def test_branding_live_preview_and_tax_options(page, live_url):
    login(page, live_url)
    button(page, "Design").click()
    button(page, "Classic").click()
    page.get_by_label("Page size").select_option("Letter")
    page.get_by_label("Footer").fill("Grüsse aus Zürich")
    expect(page.locator(".doc-classic.doc-letter")).to_contain_text("Grüsse aus Zürich")
    button(page,"Details").click()
    page.get_by_text("Discount, shipping & tax", exact=True).click()
    page.get_by_label("Invoice discount").fill("15")
    page.get_by_label("Shipping",exact=True).fill("5.25")
    page.get_by_label("Item prices include tax").check()
    expect(page.locator(".sum-total")).to_contain_text("CHF 3,371.25")
    expect(page.locator(".invoice-document")).to_contain_text("3,371.25")
    saved(page)
    page.reload()
    expect(page.locator(".doc-classic.doc-letter")).to_contain_text("Grüsse aus Zürich")
    expect(page.locator(".invoice-document")).to_contain_text("3,371.25")


def test_draft_retry_after_closed_tab_and_keyboard_shortcuts(page, live_url):
    login(page, live_url)
    edit_url = page.url
    page.route("**/api/invoices/8", lambda route: route.abort("failed"))
    page.get_by_label("Unit price 2").fill("199.95")
    page.keyboard.press("Control+s")
    expect(page.locator(".save-state.error")).to_be_visible()
    reopened = page.context.new_page()
    page.close()
    reopened.on("dialog", lambda dialog: dialog.accept())
    reopened.goto(edit_url)
    expect(reopened.get_by_label("Unit price 2")).to_have_value("199.95")
    saved(reopened)
    reopened.get_by_label("Unit price 3").press("Enter")
    expect(reopened.get_by_label("Item name 4")).to_be_focused()
    reopened.get_by_label("Item name 4").fill("Custom work")
    reopened.get_by_label("Unit price 4").fill("500")
    reopened.get_by_role("link", name="Invoices", exact=True).click()
    expect(reopened).to_have_url(live_url + "/invoices")
    reopened.goto(edit_url)
    expect(reopened.get_by_label("Item name 4")).to_have_value("Custom work")
    expect(reopened.get_by_label("Unit price 4")).to_have_value("500")
    reopened.close()


def test_lost_response_after_successful_commit_is_safe_to_retry(page, live_url):
    login(page, live_url)
    endpoint = live_url + "/api/invoices/8"

    def lose_response(route):
        assert route.fetch().ok
        route.abort("failed")

    page.route(endpoint, lose_response, times=1)
    page.get_by_label("Quantity 1").fill("9")
    expect(page.locator(".save-state.error")).to_be_visible()
    version = page.request.get(endpoint).json()["version"]
    button(page, "Retry").click()
    saved(page)
    latest = page.request.get(endpoint).json()
    assert latest["version"] == version
    assert latest["items"][0]["quantity"] == "9"
