"""Desktop and phone expense creation, recurrence and removal with real CSRF."""

import pytest
from playwright.sync_api import expect


@pytest.fixture
def workspace(page, live_url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Sign into the seeded owner account without loading the invoice editor.
    page.goto(live_url + "/login", wait_until="domcontentloaded")
    token = page.locator("input[name=csrf_token]").first.input_value()
    login = page.request.post(live_url + "/login", form={"csrf_token": token, "demo": "1"}, max_redirects=0)
    assert login.status == 302
    yield page
    assert not errors, errors


@pytest.mark.parametrize("width", [360, 1366])
def test_monthly_expenses_mobile_and_desktop(workspace, live_url, width):
    page = workspace
    page.set_viewport_size({"width": width, "height": 795})
    page.goto(live_url + "/expenses", wait_until="domcontentloaded")
    expect(page.locator(".ex-total")).to_contain_text("CHF")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="Add expense").click()
    editor = page.get_by_role("dialog")
    editor.get_by_label("Expense name").fill("Studio")
    editor.get_by_label("Total including VAT").fill("1299,50")
    editor.get_by_label("Category").select_option("premises")
    editor.get_by_role("combobox", name="Repeat").select_option("monthly")
    editor.get_by_label("VAT included").fill("0")
    editor.get_by_label("Expense date", exact=True).fill("2028-01-31")
    assert editor.evaluate("el => el.scrollWidth <= el.clientWidth")
    editor.get_by_role("button", name="Save expense").click()
    row = page.locator(".ex-row")
    expect(row).to_contain_text("Studio")
    expect(row).to_contain_text("Rent")
    page.get_by_role("button", name="Next month").click()
    expect(row.locator(".ex-date")).to_contain_text("29")
    page.get_by_role("button", name="Recurring", exact=True).click()
    row.click()
    expect(editor.get_by_label("Total including VAT")).to_have_value("1299.5")
    editor.get_by_label("Total including VAT").fill("1400")
    editor.get_by_role("button", name="Save expense").click()
    expect(row).to_contain_text("400.00")
    row.click()
    editor.get_by_role("button", name="Stop recurring expense").click()
    page.get_by_role("dialog", name="Stop recurring expense").get_by_role("button", name="Stop recurring expense").click()
    expect(row).to_have_count(0)
    page.get_by_role("button", name="Previous month").click()
    expect(row).to_contain_text("299.50")
    oid = page.locator('meta[name="workspace"]').get_attribute("content")
    expect(page.get_by_role("link", name="Business report")).to_have_attribute(
        "href", "/statistics?view=business&start=2028-01-01&end=2028-01-31&currency=CHF&workspace=" + oid)


def test_expenses_book_uploaded_receipt_once(workspace, live_url):
    from weasyprint import HTML

    page = workspace
    page.set_viewport_size({"width": 320, "height": 680})
    page.emulate_media(color_scheme="dark")
    page.goto(live_url + "/receipts", wait_until="domcontentloaded")
    pdf = HTML(string="<p>Alpine Office Supplies<br>12.04.2024<br>Total CHF 234.50<br>MWST CHF 12.50</p>").write_pdf()
    page.locator("[x-ref=upload]").set_input_files({"name": "office.pdf", "mimeType": "application/pdf", "buffer": pdf})
    expect(page.locator(".rc-row")).to_contain_text("Alpine Office Supplies")
    page.goto(live_url + "/expenses", wait_until="domcontentloaded")
    expect(page.locator(".ex-total")).to_contain_text("CHF")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="Add expense").click()
    page.get_by_role("dialog").get_by_role("button", name="From a receipt").click()
    page.locator(".ex-pick").filter(has_text="Alpine").click()
    editor = page.get_by_role("dialog", name="Add expense")
    expect(editor.get_by_label("Total including VAT")).to_have_value("234.5")
    expect(editor.get_by_label("VAT included")).to_have_value("12.5")
    expect(editor.get_by_label("Expense date", exact=True)).to_have_value("2024-04-12")
    expect(editor.get_by_role("combobox", name="Repeat")).to_be_disabled()
    expect(editor.get_by_role("button", name="Save expense")).to_be_in_viewport()
    editor.get_by_role("button", name="Save expense").click()
    expect(page.locator(".ex-row")).to_contain_text("Alpine Office Supplies")
    expect(page.locator(".ex-total")).to_contain_text("234.50")
    page.get_by_role("button", name="From a receipt").click()
    expect(page.get_by_text("No unused receipts found.")).to_be_visible()


def test_expense_upload_correct_and_cancel(workspace, live_url):
    from weasyprint import HTML
    page = workspace
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(live_url + "/expenses", wait_until="domcontentloaded")
    pdf = HTML(string="<p>Example Supplier<br>15.04.2026<br>Total CHF 96.50<br>MWST CHF 7.50</p>").write_pdf()
    file = {"name": "supplier.pdf", "mimeType": "application/pdf", "buffer": pdf}
    editor = page.get_by_role("dialog", name="Add expense")
    page.get_by_role("button", name="Add expense").click()
    expect(editor.get_by_role("button", name="Camera")).to_be_visible()
    expect(editor.locator("input[capture]")).to_have_attribute("capture", "environment")
    assert editor.evaluate("el => el.scrollWidth <= el.clientWidth")
    editor.locator('input[type="file"]:not([capture])').set_input_files(file)
    expect(editor.get_by_label("Total including VAT")).to_have_value("96.5")
    expect(editor.get_by_label("Supplier")).to_have_value("Example Supplier")
    expect(editor.get_by_role("checkbox")).to_be_checked()
    expect(editor.get_by_label("Expense date", exact=True)).to_have_value("2026-04-15")
    editor.get_by_role("button", name="Cancel").click()
    assert page.request.get(live_url + "/api/receipts").json()["total"] == 1
    page.get_by_role("button", name="Add expense").click()
    editor.get_by_label("Expense name").fill("Manual title")
    editor.locator('input[type="file"]:not([capture])').set_input_files(file)
    expect(editor).to_contain_text("Using the existing file")
    expect(editor.get_by_label("Expense name")).to_have_value("Manual title")
    editor.get_by_label("Total including VAT").fill("99.90")
    editor.get_by_role("button", name="Save expense").click()
    row = page.locator(".ex-row")
    expect(row).to_contain_text("Manual title")
    linked, = page.request.get(live_url + "/api/receipts").json()["rows"]
    assert linked["amount"] == "99.9"
    row.click()
    link = page.get_by_role("link", name="Original receipt")
    expect(link).to_be_visible()
    assert page.request.get(live_url + link.get_attribute("href")).body() == pdf


def test_expense_mobile_camera_existing_expense(workspace, live_url):
    from test_receipt_browser import photo

    page = workspace
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/expenses", wait_until="domcontentloaded")
    page.get_by_role("button", name="Add expense").click()
    editor = page.get_by_role("dialog")
    editor.get_by_label("Expense name").fill("Stationery")
    editor.get_by_label("Total including VAT").fill("25")
    editor.get_by_role("button", name="Save expense").click()
    page.locator(".ex-row").filter(has_text="Stationery").click()
    sample = photo("Papeterie Basel", "Bahnhofstrasse 12", "4051 Basel", "Datum 15.04.2025",
                   "1 x Papier             25.00", "MWST 8.1%       1.87", "TOTAL CHF 25.00", "Danke!")
    editor.locator("[x-ref=camera]").set_input_files(sample)
    expect(editor.get_by_role("link", name="Original receipt")).to_be_visible(timeout=45000)
    expect(editor.get_by_label("Expense name")).to_have_value("Stationery")
    expect(editor.get_by_role("checkbox")).not_to_be_checked()
    editor.get_by_role("button", name="Save expense").click()
    expect(editor).not_to_be_visible()
    page.locator(".ex-row").filter(has_text="Stationery").click()
    expect(editor.get_by_role("link", name="Original receipt")).to_be_visible()
    receipt, = page.request.get(live_url + "/api/receipts").json()["rows"]
    assert receipt["source"] == "ocr" and receipt["day"] == "2025-04-15"


def test_expense_attachment_on_one_recurring_date(workspace, live_url):
    from weasyprint import HTML

    page = workspace
    page.set_viewport_size({"width": 320, "height": 680})
    page.emulate_media(color_scheme="dark")
    page.goto(live_url + "/expenses", wait_until="domcontentloaded")
    page.get_by_role("button", name="Add expense").click()
    editor = page.get_by_role("dialog")
    editor.get_by_label("Expense name").fill("Desk rental")
    editor.get_by_label("Total including VAT").fill("250")
    editor.get_by_role("combobox", name="Repeat").select_option("monthly")
    editor.get_by_label("Expense date", exact=True).fill("2026-01-31")
    editor.get_by_role("button", name="Save expense").click()
    row = page.locator(".ex-row")
    expect(row).to_contain_text("Desk rental")
    page.get_by_role("button", name="Next month").click()
    expect(row.locator(".ex-date")).to_contain_text("28")
    row.click()
    pdf = HTML(string="<p>Studio<br>28.02.2026<br>Total CHF 195.50</p>").write_pdf()
    editor.locator("[x-ref=file]").set_input_files({"name": "rent.pdf", "mimeType": "application/pdf", "buffer": pdf})
    expect(editor.get_by_role("link", name="Original receipt")).to_be_visible()
    expect(editor).to_contain_text("apply to this date only")
    assert editor.evaluate("el => el.scrollWidth <= el.clientWidth")
    editor.get_by_label("Total including VAT").fill("195.50")
    editor.get_by_role("button", name="Save expense").click()
    expect(row).to_contain_text("195.50")
    page.get_by_role("button", name="Next month").click()
    expect(row.locator(".ex-date")).to_contain_text("31")
    expect(row).to_contain_text("250.00")
