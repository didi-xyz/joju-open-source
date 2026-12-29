"""Desktop and mobile filing, persistent customer and product dialogs."""
import pytest
from playwright.sync_api import expect

from test_editor import button, open_new
from test_management import workspace  # noqa: F401


def protected_form(page, field, close="Cancel"):
    dialog = page.get_by_role("dialog")
    control = dialog.get_by_label(field, exact=True)
    control.fill("Keep this field")
    page.mouse.click(1, 1)
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(control).to_have_value("Keep this field")
    button(dialog, close).click()
    expect(dialog).not_to_be_visible()


def test_protect_directory_and_editor_forms(workspace, live_url):
    page = workspace
    page.set_default_timeout(15000)
    page.goto(live_url + "/customers")
    button(page, "New customer").click()
    protected_form(page, "Company or full name")
    page.goto(live_url + "/products")
    button(page, "New item").click()
    protected_form(page, "Product or service name", "Close")
    page.set_viewport_size({"width": 375, "height": 844})
    open_new(page, live_url)
    button(page, "New customer").click()
    protected_form(page, "Company or name", "Close")
    button(page, "Add item").click()
    page.get_by_label("Item name 1").fill("New task")
    page.locator(".line-entry .create-row").click()
    protected_form(page, "Product or service")


def test_guest_billing_stays_open(page, live_url):
    page.goto(live_url + "/free?lang=en")
    page.locator(".guest-people .contact-extra").last.click()
    protected_form(page, "Company or name")


@pytest.mark.parametrize("width", [320, 1366])
def test_invoice_archive_delete_and_restore(workspace, live_url, width):
    page = workspace
    page.set_default_timeout(15000)
    page.set_viewport_size({"width": width, "height": 840})
    page.goto(live_url + "/invoices")
    if width == 320:
        page.evaluate("document.documentElement.dataset.theme='dark'")
    row = page.locator("tbody tr").filter(has_text="INV-1048")
    menu = button(row, "Manage document · INV-1048")
    menu.click()
    dialog = page.get_by_role("dialog")
    button(dialog, "Archive").click()
    expect(row).to_have_count(0)
    button(page.locator(".mg-folders"), "Archive").click()
    expect(row).to_have_count(1)
    page.reload()
    menu.click()
    button(dialog, "Restore").click()
    expect(row).to_have_count(0)
    button(page.locator(".mg-folders"), "Active").click()
    menu.click()
    button(dialog, "Delete").click()
    expect(dialog).to_contain_text("permanently deletes")
    button(dialog, "Cancel").click()
    menu.click()
    button(dialog, "Delete").click()
    expect(dialog).to_contain_text("permanently deletes")
    button(dialog, "Delete").click()
    expect(row).to_have_count(0)
    assert page.request.get(live_url + "/api/invoices/8").status == 404
    other = page.locator("tbody tr").filter(has_text="INV-1047")
    button(other, "Manage document · INV-1047").click()
    button(dialog, "Delete").click()
    expect(dialog).to_contain_text("disables its shared link")
    button(dialog, "Delete").click()
    expect(other).to_have_count(0)
    button(page.locator(".mg-folders"), "Trash").click()
    other.get_by_role("link", name="INV-1047", exact=True).click()
    expect(page.locator(".mg-head")).to_contain_text("Trash")
    expect(page.get_by_role("button", name="Share", exact=True)).not_to_be_visible()
    button(page.locator(".mg-head"), "Restore · INV-1047").click()
    expect(page.get_by_role("button", name="Share", exact=True)).to_be_visible()
    assert page.locator(".main-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
