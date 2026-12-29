"""Exercise the common invoice and quote entry steps with the real browser."""
import pytest
from playwright.sync_api import expect

from test_editor import button, login, no_overflow, open_new, saved


@pytest.mark.parametrize("width", [320, 1440])
def test_inline_delete_and_multiple_undo_keep_item_details(page, live_url, width):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": width, "height": 850})
    page.emulate_media(color_scheme="dark")
    login(page, live_url)
    expect(page.locator(".line-actions .remove")).to_have_count(3)
    before = page.request.get(live_url + "/api/invoices/8").json()["items"]
    expect(page.locator(".row-extra").first).to_be_hidden()
    with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/api/invoices/8")):
        button(page, "Delete item 2").click()
    expect(page.locator(".line-entry")).to_have_count(2)
    expect(page.get_by_label("Item name 2")).to_have_value(before[2]["name"])
    button(page, "Delete item 1").click()
    expect(page.locator(".line-entry")).to_have_count(1)
    undo = button(page, "Undo")
    expect(undo).to_be_in_viewport()
    undo.click()
    undo.click()
    expect(undo).to_be_hidden()
    expect(page.locator(".line-entry")).to_have_count(3)
    saved(page)
    assert before == page.request.get(live_url + "/api/invoices/8").json()["items"]
    no_overflow(page)
    assert not errors


def test_new_invoice_guides_to_missing_customer_and_line(page, live_url):
    page.set_viewport_size({"width": 375, "height": 810})
    login(page, live_url)
    open_new(page, live_url)
    expect(button(page, "Add item")).to_be_in_viewport()
    button(page, "Preview").click()
    button(page, "Finalize").click()
    customer = page.get_by_role("combobox", name="Search customers")
    expect(customer).to_be_focused()
    customer.fill("lind")
    page.locator("#customer-results [role=option] .person-meta").filter(has_text="Atelier Linden").click()
    button(page, "Finalize").click()
    expect(button(page, "Add item")).to_be_focused()
    button(page, "Add item").click()
    button(page, "Finalize").click()
    expect(page.get_by_label("Item name 1")).to_be_focused()
    expect(page.get_by_role("dialog")).to_be_hidden()
    saved(page)


def test_quote_preserves_validity_and_shows_percentage_discounts(page, live_url):
    login(page, live_url)
    page.goto(live_url + "/quotes/new")
    button(page, "More options").click()
    page.get_by_label("Validity in days").fill("90")
    page.get_by_label("Validity in days").press("Tab")
    expect(page.locator("summary").filter(has_text="Payment details")).to_have_count(0)
    page.get_by_role("combobox", name="Search customers").fill("lind")
    page.locator("#customer-results [role=option] .person-meta").filter(has_text="Atelier Linden").click()
    expect(page.get_by_label("Validity in days")).to_have_value("90")
    button(page, "Add item").click()
    page.get_by_label("Item name 1").fill("Planning")
    page.get_by_label("Unit price 1").fill("100")
    button(page, "Item options 1").click()
    page.get_by_label("Discount %", exact=True).fill("5")
    expect(page.locator(".line-amount")).to_contain_text("−5%")
    page.get_by_text("Discount, shipping & tax", exact=True).click()
    page.get_by_label("Quote discount").fill("15")
    expect(page.locator(".sum-box")).to_contain_text("15%")
    expect(page.locator(".sum-box")).to_contain_text("−14.25")
    saved(page)
    page.reload()
    expect(page.locator(".sum-box")).to_contain_text("15%")
    expect(page.locator(".line-amount")).to_contain_text("−5%")
    button(page, "More options").click()
    expect(page.get_by_label("Validity in days")).to_have_value("90")
