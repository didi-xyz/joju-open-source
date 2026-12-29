"""Full-page attachment previews and shortcuts, exercised against the actual editor."""
from io import BytesIO

from PIL import Image
from playwright.sync_api import expect
from pypdf import PdfWriter


def _uploads():
    stream = BytesIO()
    pdf = PdfWriter()
    pdf.add_blank_page(width=1400, height=350)
    pdf.add_blank_page(width=350, height=1400).rotate(90)
    pdf.write(stream)
    image = BytesIO()
    Image.new("RGB", (1240, 360), "#006653").save(image, format="PNG")
    return [
        {"name": "hours.pdf", "mimeType": "application/pdf", "buffer": stream.getvalue()},
        {"name": "site.png", "mimeType": "image/png", "buffer": image.getvalue()},
    ]


def test_attachment_pages_in_mobile_editor_and_desktop_detail(page, live_url):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.locator("summary").filter(has_text="Attachments").click()
    page.get_by_label("Upload attachment").set_input_files(_uploads())
    files = page.locator(".attached-file")
    expect(files).to_have_count(2)
    sheets = page.locator(".attachment-sheet")
    expect(sheets).to_have_count(3)
    files.last.get_by_role("button", name="Preview").click()
    expect(sheets.last).to_be_in_viewport()
    expect(sheets.last).to_contain_text("site.png")
    page.locator(".preview-files").click()
    expect(sheets.first).to_be_in_viewport()
    expect(sheets.nth(1)).to_contain_text("2 / 2")
    for sheet in sheets.all():
        sheet.scroll_into_view_if_needed()
        expect(sheet.locator("img")).to_have_js_property("naturalHeight", 1350, timeout=15000)
    for width in (320, 390, 1024, 1440):
        page.set_viewport_size({"width": width, "height": 840})
        page.wait_for_function("""() => {
            const a = document.querySelector('.attachment-image').getBoundingClientRect()
            const b = document.querySelector('.paper-frame').getBoundingClientRect()
            const bar = document.querySelector('.preview-bar')
            const viewer = document.querySelector('.preview-scroll')
            return a.width > 0 && Math.abs(a.width - b.width) < 1 &&
              Math.abs(a.height - a.width * 297 / 210) < 2 && bar.scrollWidth <= bar.clientWidth &&
              viewer.scrollWidth <= viewer.clientWidth + 1
        }""", timeout=5000)
    page.get_by_role("button", name="Zoom in").click()
    assert abs(page.locator(".paper-frame").bounding_box()["width"] -
               page.locator(".attachment-image").first.bounding_box()["width"]) < 1
    files.first.get_by_role("checkbox").uncheck()
    expect(sheets).to_have_count(1)
    expect(sheets.first).to_contain_text("site.png")
    page.goto(live_url + "/invoices/8")
    expect(sheets).to_have_count(1)
    expect(sheets.locator("img")).to_have_js_property("naturalHeight", 1350)
    page.locator(".mg-attachments summary").click()
    expect(sheets).to_be_hidden()
    page.locator(".mg-attachments summary").click()
    expect(sheets).to_be_visible()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 844})
        page.wait_for_function("""() => Math.abs(document.querySelector('.mg-paper .invoice-document')
            .getBoundingClientRect().width - document.querySelector('.attachment-image')
            .getBoundingClientRect().width) < 1""", timeout=5000)
    page.goto(live_url + "/invoices/8/edit")
    page.locator("summary").filter(has_text="Attachments").click()
    files.last.get_by_role("button", name="Remove attachment").click()
    expect(sheets).to_have_count(0)
    assert not errors


def test_phone_shortcuts_and_more_menu(page, live_url):
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices")
    shortcuts = page.locator(".phone-links")
    expect(shortcuts.locator("a,button")).to_have_text(["Invoices", "Receipts", "Statistics", "More"])
    expect(shortcuts.locator("[aria-current]")).to_have_text("Invoices")
    expect(page.locator(".masthead .new-invoice")).to_be_visible()
    shortcuts.get_by_role("link", name="Statistics").click()
    page.wait_for_url("**/statistics")
    expect(shortcuts.locator("[aria-current]")).to_have_text("Statistics")
    shortcuts.get_by_role("button").click()
    menu = page.locator("#workspace-menu")
    expect(menu).to_be_visible()
    expect(menu.locator("a[href='/invoices']")).to_be_hidden()
    expect(menu.locator("a[href='/settings/access']")).to_be_visible()
    menu.locator("a[href='/projects']").click()
    page.wait_for_url("**/projects")
    expect(shortcuts.locator("button.active")).to_be_visible()
    shortcuts.locator("a[href='/receipts']").click()
    page.wait_for_url("**/receipts")
    page.locator(".masthead .new-invoice").click()
    page.wait_for_url("**/edit")
    expect(shortcuts).to_be_hidden()
