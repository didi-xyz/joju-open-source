"""Exercise real PDF and draft downloads, substituting only the OS app picker."""

from email import policy
from email.parser import BytesParser
from io import BytesIO

from playwright.sync_api import expect
from pypdf import PdfReader

from test_live_preview import _uploads


def free_invoice(page, live_url):
    page.goto(live_url + "/free?lang=en")
    page.get_by_label("Your business", exact=True).fill("Alpine Studio")
    page.get_by_label("Customer name", exact=True).fill("Client AG")
    page.get_by_label("Item name 1").fill("Editing")
    page.get_by_label("Unit price 1").fill("123.45")


def mock_picker(page):
    page.add_init_script("""
      Object.defineProperty(navigator,'userActivation',{value:{isActive:true}});
      Object.defineProperty(navigator,'canShare',{writable:true,value:({files})=>files.length>0});
      Object.defineProperty(navigator,'share',{value:async ({title,files})=>{
        window.shared = {title,files:await Promise.all(files.map(async file =>
          [file.name,file.type,await file.slice(0,4).text()]))};
        if(window.cancelShare)throw new DOMException('cancel','AbortError');
      }});
    """)


def test_guest_native_share_expired_activation_and_cancellation(page, live_url):
    mock_picker(page)
    page.set_viewport_size({"width": 375, "height": 760})
    calls = []
    page.on("request", lambda r: calls.append(r.url))
    free_invoice(page, live_url)
    button = page.get_by_role("button", name="Share", exact=True)
    page.evaluate("window.cancelShare=true")
    button.click()
    page.wait_for_function("!!window.shared")
    assert page.evaluate("window.shared.files") == [["0001.pdf", "application/pdf", "%PDF"]]
    expect(button).to_be_enabled()
    expect(page.get_by_role("dialog")).to_be_hidden()
    expect(page.locator(".editor-error")).to_be_hidden()
    page.evaluate("window.shared=null; window.cancelShare=false; navigator.userActivation.isActive=false")
    button.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    assert not page.evaluate("window.shared")
    dialog.get_by_role("button", name="Choose an app").click()
    page.wait_for_function("!!window.shared")
    expect(dialog).to_be_hidden()
    assert not [url for url in calls if any(p in url for p in ("/email-draft", "/api/", "/invoices/"))]
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0


def test_guest_email_draft_includes_pdf_and_uses_no_account(page, live_url):
    page.add_init_script("Object.defineProperty(navigator, 'share', {value:undefined})")
    page.set_viewport_size({"width": 320, "height": 780})
    calls = []
    page.on("request", lambda r: calls.append(r.url))
    free_invoice(page, live_url)
    page.get_by_role("button", name="Share", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("already attached")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    with page.expect_download() as result:
        dialog.get_by_role("button", name="Download email draft").click()
    assert result.value.suggested_filename == "0001.eml"
    mail = BytesParser(policy=policy.default).parsebytes(result.value.path().read_bytes())
    assert mail["X-Unsent"] == "1"
    [pdf] = mail.iter_attachments()
    assert pdf.get_content_type() == "application/pdf"
    assert "Alpine Studio" in PdfReader(BytesIO(pdf.get_payload(decode=True))).pages[0].extract_text()
    assert sum(url.endswith("/free/email-draft") for url in calls) == 1
    assert not [url for url in calls if any(p in url for p in ("/api/", "/invoices/", "/free/pdf"))]
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0


def test_guest_share_rechecks_document_and_real_file(page, live_url):
    mock_picker(page)
    free_invoice(page, live_url)
    button = page.get_by_role("button", name="Share", exact=True)

    def edit_during_export(route):
        page.get_by_label("Unit price 1").fill("765.43")
        route.continue_()

    page.route("**/free/pdf", edit_during_export, times=1)
    button.click()
    expect(page.locator(".editor-error")).to_contain_text("document changed")
    assert not page.evaluate("window.shared")
    # The browser supports small files only, so the PDF probe passes but the real invoice fails.
    page.evaluate("() => { navigator.canShare=({files})=>files[0].size < 128 }")
    button.click()
    expect(page.get_by_role("dialog")).to_contain_text("already attached")
    assert not page.evaluate("window.shared")


def test_editor_shares_current_draft_and_its_files_without_issuing(page, live_url):
    mock_picker(page)
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.locator("summary").filter(has_text="Attachments").click()
    page.get_by_label("Upload attachment").set_input_files(_uploads())
    files = page.locator(".attached-file")
    expect(files).to_have_count(2)
    files.last.get_by_role("checkbox").uncheck()
    button = page.get_by_role("button", name="Share", exact=True)
    expect(button).to_be_enabled()
    page.get_by_label("Unit price 1").fill("777.00")
    button.click()
    page.wait_for_function("!!window.shared")
    included = page.evaluate("window.shared.files")
    assert len(included) == 2 and included[0][1:] == ["application/pdf", "%PDF"]
    assert included[1][:2] == ["site.png", "image/png"]
    latest = page.request.get(live_url + "/api/invoices/8").json()
    assert latest["items"][0]["price"] == "777" and latest["state"] == "draft" and not latest["active_link"]
    page.evaluate("Object.defineProperty(window,'File',{value:undefined})")
    button.click()
    expect(page.get_by_role("dialog")).to_contain_text("site.png")
    with page.expect_download() as result:
        page.get_by_role("button", name="Download email draft").click()
    mail = BytesParser(policy=policy.default).parsebytes(result.value.path().read_bytes())
    pdf, image = mail.iter_attachments()
    assert mail["X-Unsent"] == "1" and mail["To"] == latest["customer"]["email"]
    assert len(PdfReader(BytesIO(pdf.get_payload(decode=True))).pages) >= 3
    assert image.get_filename() == "site.png"
