"""Exercise joju's real local reader and the complete filing flow on a narrow viewport."""
from joju_mailbox import confirm_in_browser
from io import BytesIO
from zipfile import ZipFile

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import expect


def photo(*lines):
    picture = Image.new("RGB", (720, 850), "white")
    if lines:
        try:
            font = ImageFont.truetype("arial.ttf", 42)
        except OSError:
            font = ImageFont.truetype("DejaVuSans.ttf", 42)
        drawer = ImageDraw.Draw(picture)
        for i, line in enumerate(lines):
            drawer.text((28, 18 + i * 85), line, fill="black", font=font)
    output = BytesIO()
    picture.save(output, "PNG")
    return dict(name="camera.png", mimeType="image/png", buffer=output.getvalue())


def test_employee_filter_and_export_on_mobile(page, browser, live_url, monkeypatch):
    from urllib.parse import urlsplit
    from app import receipt_reader

    monkeypatch.setattr(receipt_reader, "_ocr", lambda _: "Atelier\nDatum 07.04.2025\nTotal CHF 21.40")
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_viewport_size({"width": 375, "height": 812})
    page.goto(live_url + "/")
    page.locator(".demo-button").click()
    page.wait_for_url("**/edit")
    page.goto(live_url + "/receipts")
    page.locator("[x-ref=upload]").set_input_files(photo("Owner upload"))
    expect(page.locator(".rc-row")).to_have_count(1)
    expect(page.locator(".rc-worker")).to_be_hidden()
    invite = page.evaluate("data => api('/settings/access', 'POST', data)", {
        "email": "worker@example.test", "role": "editor", "permissions": ["receipts"],
    })
    worker = browser.new_page(viewport={"width": 375, "height": 812})
    worker.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        worker.goto(live_url + "/invite#" + urlsplit(invite["link"]).fragment)
        worker.get_by_label("Your name").fill("Employee One")
        worker.locator("input[type=password]").fill("employee-test-pass")
        worker.locator("[name=accept_terms]").check()
        worker.get_by_role("button", name="Create account and accept").click()
        confirm_in_browser(worker)
        worker.wait_for_url("**/receipts")
        evidence = photo("Worker upload")
        worker.locator("[x-ref=upload]").set_input_files(evidence)
        expect(worker.locator(".rc-row")).to_have_count(1)
        expect(worker.locator(".rc-worker")).to_have_count(0)
    finally:
        worker.close()
    page.reload()
    rows = page.locator(".rc-row")
    expect(rows).to_have_count(2)
    page.get_by_role("combobox", name="Employee").select_option(label="Employee One")
    expect(rows).to_have_count(1)
    assert page.locator(".rc-toolbar").evaluate("el => el.scrollWidth <= el.clientWidth")
    rows.first.click()
    # Alpine renders the contents one tick before showModal() opens the dialog.
    # Sending Escape during that tick leaves the dialog covering Export.
    review = page.locator(".rc-review")
    expect(review).to_be_visible()
    expect(review.locator(".rc-uploader")).to_contain_text("Employee One")
    page.keyboard.press("Escape")
    expect(review).to_be_hidden()
    page.get_by_role("button", name="Export", exact=True).click()
    dialog = page.locator(".rc-export")
    expect(dialog.locator(".rc-uploader")).to_contain_text("Employee One")
    with page.expect_download() as saved:
        dialog.get_by_role("button", name="Originals + Excel").click()
    with ZipFile(saved.value.path()) as archive:
        index, path = archive.namelist()
        assert index == "receipts.xlsx" and archive.read(path) == evidence["buffer"]
    # Removing the sole upload by this employee must clear the now-hidden filter.
    rows.first.click()
    page.get_by_role("button", name="Delete receipt").click()
    page.get_by_role("button", name="Delete permanently").click()
    expect(page.locator(".rc-worker")).not_to_be_visible()
    expect(rows).to_have_count(1)
    rows.first.click()
    expect(page.locator(".rc-review .rc-uploader")).not_to_contain_text("Employee One")
    assert not errors


def test_permanent_delete_confirmation_archive_and_cancel(page, live_url, monkeypatch):
    from app import receipt_reader

    monkeypatch.setattr(receipt_reader, "_ocr", lambda _: "")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_viewport_size({"width": 360, "height": 790})
    page.goto(live_url + "/")
    page.locator(".demo-button").click()
    page.wait_for_url("**/edit")
    page.goto(live_url + "/receipts")
    page.locator("[x-ref=upload]").set_input_files(photo("Remove me"))
    row = page.locator(".rc-row").first
    row.click()
    detail = page.locator(".rc-review")
    remove = detail.get_by_role("button", name="Delete receipt")
    remove.click()
    confirm = page.locator(".rc-delete")
    expect(confirm).to_be_visible()
    expect(confirm).to_contain_text("camera.png")
    expect(confirm).to_contain_text("backups")
    expect(confirm.get_by_role("button", name="Cancel")).to_be_focused()
    assert confirm.evaluate("el => el.scrollWidth <= el.clientWidth")
    confirm.get_by_role("button", name="Cancel").click()
    expect(detail).to_be_visible()
    remove.click()
    confirm.get_by_role("button", name="Archive instead").click()
    expect(detail).not_to_be_visible()
    expect(row).not_to_be_visible()
    page.locator(".rc-filters button").last.click()
    row.click()
    expect(detail.get_by_role("button", name="Restore")).to_be_visible()
    remove.click()
    expect(confirm.get_by_role("button", name="Archive instead")).not_to_be_visible()
    confirm.get_by_role("button", name="Delete permanently").click()
    expect(confirm).not_to_be_visible()
    expect(detail).not_to_be_visible()
    expect(row).not_to_be_visible()
    assert page.request.get(live_url + "/api/receipts?folder=archive").json()["total"] == 0
    assert not errors


def test_receipt_capture_filing_and_export(page, live_url):
    from weasyprint import HTML
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/")
    page.locator(".demo-button").click()
    page.wait_for_url("**/edit")
    page.goto(live_url + "/receipts")
    camera = page.locator("[x-ref=camera]")
    expect(camera).to_have_attribute("capture", "environment")
    expect(page.locator(".rc-blank").first).to_be_visible()
    sample = photo("Papeterie Basel", "Bahnhofstrasse 12", "4051 Basel", "Datum 15.04.2025",
                   "1 x Papier             25.00", "MWST 8.1%       1.87", "TOTAL CHF 25.00", "Danke!")
    camera.set_input_files(sample)
    rows = page.locator(".rc-row")
    expect(rows).to_have_count(1, timeout=45000)
    expect(rows.first).to_contain_text("25.00")
    expect(rows.first).to_contain_text("2025")
    expect(rows.first).to_contain_text("Basel")
    data = page.request.get(live_url + "/api/receipts?folder=2025-04").json()["rows"][0]
    assert data["source"] == "ocr" and data["day"] == "2025-04-15"

    blank = photo()
    pdf = dict(name="meal.pdf", mimeType="application/pdf", buffer=HTML(string="""
        <h1>Restaurant Zürich</h1><p>15.06.2024</p><p>Total CHF 49.00</p>""").write_pdf())
    page.locator("[x-ref=upload]").set_input_files([blank, sample, pdf])
    expect(rows).to_have_count(3, timeout=30000)
    expect(page.locator(".rc-summary")).to_contain_text("1 already uploaded")
    page.locator(".rc-filters button").nth(1).click()
    expect(rows).to_have_count(1)
    rows.first.click()
    detail = page.locator(".rc-review")
    expect(detail).to_be_visible()
    detail.get_by_label("Year", exact=True).fill("2023")
    detail.get_by_role("combobox", name="Month").select_option("02", timeout=4000)
    detail.get_by_label("Merchant").fill("Manual Shop")
    detail.get_by_role("button", name="Save receipt").click()
    expect(detail).not_to_be_visible()
    expect(rows).to_have_count(0)
    page.locator(".rc-dates select").first.select_option("2023")
    page.locator(".rc-dates select").nth(1).select_option("02")
    expect(rows.first).to_contain_text("Manual Shop")
    found = page.request.get(live_url + "/api/receipts?folder=2023-02").json()["rows"]
    assert len(found) == 1 and not found[0]["day"]
    page.get_by_role("button", name="Export", exact=True).click()
    dialog = page.locator(".rc-export")
    expect(dialog.get_by_label("From", exact=True)).to_have_value("2023-02-01")
    expect(dialog.get_by_label("To", exact=True)).to_have_value("2023-02-28")
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Originals + Excel").click()
    with ZipFile(download.value.path()) as archive:
        index, original = archive.namelist()
        assert index == "receipts.xlsx" and original.startswith("2023/02/")
        assert archive.read(original) == blank["buffer"]
    page.goto(live_url + "/statistics")
    page.locator("#rp-export").click()
    page.get_by_role("link", name="Export receipts for these dates").click()
    expect(dialog).to_be_visible()
    from urllib.parse import parse_qs, urlsplit
    params = parse_qs(urlsplit(page.url).query)
    expect(dialog.get_by_label("From", exact=True)).to_have_value(params["start"][0])
    expect(dialog.get_by_label("To", exact=True)).to_have_value(params["end"][0])
    assert not errors
