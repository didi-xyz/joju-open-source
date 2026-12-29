"""Keep mobile exports, retries and in-flight edits tied to the right document."""

from playwright.sync_api import expect
from pypdf import PdfReader

from test_editor_share import free_invoice
from test_management import workspace  # noqa: F401


def test_guest_actions_focus_first_missing_field_before_sharing(page, live_url):
    page.add_init_script("Object.defineProperty(navigator, 'share', {value:undefined})")
    page.set_viewport_size({"width": 360, "height": 760})
    exports = []
    page.on("request", lambda r: exports.append(r.url))
    page.goto(live_url + "/free?lang=en")
    share = page.locator(".editor-share")
    download = page.locator(".download")
    business = page.get_by_label("Your business", exact=True)
    customer = page.get_by_label("Customer name", exact=True)
    number = page.locator(".doc-number input")
    item = page.get_by_label("Item name 1")
    quantity = page.get_by_label("Quantity 1")
    page.get_by_role("button", name="Preview", exact=True).click()
    share.click()
    expect(business).to_be_focused()
    expect(page.get_by_role("dialog")).to_be_hidden()
    business.fill("Studio")
    download.click()
    expect(customer).to_be_focused()
    customer.fill("Client AG")
    number.fill("")
    page.get_by_role("button", name="Design", exact=True).click()
    share.click()
    expect(number).to_be_focused()
    number.fill("2026-01")
    download.click()
    expect(item).to_be_focused()
    item.fill("Design")
    quantity.fill("0")
    share.click()
    expect(quantity).to_be_focused()
    quantity.fill("1")
    page.get_by_label("Unit price 1").press("Enter")
    expect(page.get_by_label("Item name 2")).to_be_focused()
    share.click()
    expect(page.get_by_role("dialog")).to_contain_text("2026-01.pdf")
    expect(page.locator(".editor-error")).to_be_hidden()
    assert not any(url.endswith(("/free/email-draft", "/free/pdf")) for url in exports)


def test_preview_hides_old_values_until_a_successful_retry_or_edit(page, live_url):
    page.set_viewport_size({"width": 375, "height": 780})
    free_invoice(page, live_url)
    paper = page.locator(".paper-content")
    price = page.get_by_label("Unit price 1")
    alert = page.locator(".preview-alert")
    expect(paper).to_contain_text("123.45")
    page.evaluate("""() => {
        const original = window.fetch
        window.fetch = async (url, options) => {
            if (url !== '/free/preview') return original(url, options)
            window.fetch = original
            throw new TypeError('NetworkError')
        }
    }""")
    price.fill("987.65")
    page.get_by_role("button", name="Preview", exact=True).click()
    expect(alert).to_contain_text("connection")
    expect(paper).to_be_hidden()
    alert.get_by_role("button", name="Retry").click()
    expect(paper).to_be_visible()
    expect(paper).to_contain_text("987.65")
    expect(alert).to_be_hidden()
    page.get_by_role("button", name="Details", exact=True).click()
    price.fill("-1")
    page.get_by_role("button", name="Preview", exact=True).click()
    expect(alert).to_contain_text("Price")
    expect(paper).to_be_hidden()
    alert.get_by_role("button", name="Edit details").click()
    price.fill("80")
    page.get_by_role("button", name="Preview", exact=True).click()
    expect(paper).to_be_visible()
    expect(paper).to_contain_text("80.00")


def test_edit_during_draft_download_never_emits_outdated_pdf(workspace):
    page = workspace
    downloads = []
    page.on("download", downloads.append)
    name = page.get_by_label("Item name 1")

    # Pause only delivery to the editor. The real PDF must have been rendered
    # before another autosave could invalidate the version at the server.
    page.evaluate("""() => {
        const original = window.fetch
        window.fetch = async (url, options) => {
            const response = await original(url, options)
            if (String(url).startsWith('/invoices/8/pdf?')) {
                window.fetch = original
                await new Promise(resolve => window.finishDownload = resolve)
            }
            return response
        }
    }""")
    page.locator(".download").click()
    page.wait_for_function("!!window.finishDownload", timeout=20000)
    name.fill("Updated service")
    page.evaluate("window.finishDownload()")
    expect(page.locator(".toast.error")).to_contain_text("document changed", timeout=15000)
    assert downloads == []
    with page.expect_download(timeout=15000) as result:
        page.locator(".download").click()
    assert "Updated service" in PdfReader(result.value.path()).pages[0].extract_text()
