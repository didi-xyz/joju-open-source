"""Document sharing stays local. Only the person using the mail client sends it."""
from email import policy
from email.parser import BytesParser
from io import BytesIO
from unittest.mock import patch

from playwright.sync_api import expect
from pypdf import PdfReader

from app import create_app
from app.extensions import db


def test_unsent_draft_keeps_attachments_without_smtp():
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False, "DEMO_MODE": True,
        "SMTP_HOST": "unused.test", "SMTP_FROM": "sender@company.test",
    })
    with app.app_context():
        db.create_all()
        result = app.test_cli_runner().invoke(args=["seed-demo"])
        assert result.exit_code == 0, result.exception
    c = app.test_client()
    assert c.post("/login", data={"demo": "1"}).status_code == 302
    path = "/api/invoices/8"
    draft = c.get(path).json
    assert c.post(path + "/email-draft", json={}).status_code == 409
    local = c.post(path + "/email-draft", json={"version": draft["version"]})
    assert local.status_code == 200 and local.mimetype == "message/rfc822"
    assert c.get(path).json == draft
    response = c.post(path + "/attachments?version=" + str(draft["version"]),
                      data={"file": (BytesIO(c.get("/invoices/7/pdf").data), "timesheet.pdf")})
    assert response.status_code == 200
    assert c.post(path + "/email-draft", json={"version": draft["version"]}).status_code == 409
    assert c.get(f'/invoices/8/pdf?version={draft["version"]}').status_code == 409
    assert c.delete(path + f'/attachments/{response.json["attachments"][0]["id"]}?version={draft["version"]}').status_code == 409
    response = c.post(path + "/attachments?version=" + str(response.json["version"]),
                      data={"file": (BytesIO(c.get("/invoices/6/pdf").data), "separate.pdf"),
                            "append_to_pdf": "false"})
    assert response.status_code == 200
    issued = c.post(path + "/issue", json={"version": response.json["version"]}).json
    with patch("smtplib.SMTP") as plain, patch("smtplib.SMTP_SSL") as secure:
        assert c.post(path + "/send", json={"email": "recipient@company.test"}).status_code == 404
        bad = "a@work.test\r\nBcc: other@work.test"
        assert c.post(path + "/email-draft", json={"email": bad}).status_code == 422
        response = c.post(path + "/email-draft", json={"email": "recipient@company.test"})
        assert response.status_code == 200 and response.mimetype == "message/rfc822"
        assert "no-store" in response.headers["Cache-Control"]
        assert "attachment" in response.headers["Content-Disposition"]
        message = BytesParser(policy=policy.default).parsebytes(response.data)
        assert message["X-Unsent"] == "1" and "From" not in message and "Bcc" not in message
        assert message["To"] == "recipient@company.test"
        attachments = list(message.iter_attachments())
        assert [file.get_filename() for file in attachments] == ["INV-1048.pdf", "separate.pdf"]
        pdf = PdfReader(BytesIO(attachments[0].get_payload(decode=True)))
        assert len(pdf.pages) == 2 and "Nordlicht AG" in pdf.pages[0].extract_text()
        assert "INV-1047" in pdf.pages[1].extract_text()
        separate = PdfReader(BytesIO(attachments[1].get_payload(decode=True)))
        assert "INV-1046" in separate.pages[0].extract_text()
        current = c.get(path).json
        assert current["delivery_status"] == "unsent" and not current["active_link"]
        assert current["version"] == issued["version"]
        sent = c.post(path + "/mark-sent", json={"version": current["version"]}).json
        assert sent["delivery_status"] == "sent" and sent["history"][0]["action"] == "marked_sent"
        assert c.post(path + "/mark-sent", json={"version": current["version"]}).status_code == 409
        plain.assert_not_called()
        secure.assert_not_called()


def open_document(page, live_url):
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices/7")
    page.get_by_role("button", name="Share", exact=True).click()
    return page.get_by_role("dialog")


def test_mail_app_and_download_in_desktop_browser(page, live_url):
    page.add_init_script("Object.defineProperty(navigator,'share',{value:undefined})")
    dialog = open_document(page, live_url)
    expect(dialog.get_by_role("button", name="Download draft")).to_have_class("mg-btn primary")
    expect(dialog.get_by_role("button", name="Open email app without attachments")).to_be_visible()
    recipient = dialog.get_by_label("Recipient")
    recipient.fill("sales+zuerich@example.test")
    dialog.get_by_text("Edit subject and message").click()
    assert "INV-1047" in dialog.get_by_label("Subject").input_value()
    dialog.get_by_label("Subject").fill("March invoice")
    dialog.get_by_label("Message", exact=True).fill("Please see the attached invoice.")
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Download draft").click()
    assert download.value.suggested_filename == "INV-1047.eml"
    message = BytesParser(policy=policy.default).parsebytes(download.value.path().read_bytes())
    assert message["To"] == "sales+zuerich@example.test"
    assert message["Subject"] == "March invoice"
    assert message.get_body().get_content().strip() == "Please see the attached invoice."
    assert len(list(message.iter_attachments())) == 1
    expect(dialog.get_by_role("button", name="Share files via")).to_be_hidden()
    # Check composition without launching a desktop app on the host.
    uri = page.evaluate("""() => {
      const win = {location:{}};
      const mail = new Function('window', 'return (' + documentMail.toString() + ')()')(win);
      mail.openMail('sales+zuerich@example.test', {
        subject:'Invoice\\r\\nBcc: A/B 1', body:'Anbei\\nZürich & Co'
      });
      return win.location.href;
    }""")
    assert uri.startswith("mailto:sales%2Bzuerich@example.test?subject=Invoice%20Bcc%3A%20A%2FB%201&body=Anbei")
    assert "Z%C3%BCrich%20%26%20Co" in uri and "bcc=" not in uri.lower()
    dialog.get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Mark as sent").click()
    dialog.get_by_role("button", name="Mark as sent").click()
    expect(page.get_by_text("Marked as sent", exact=True).first).to_be_visible()


def test_native_share_uses_real_file_and_cancellation_is_private(page, live_url):
    page.set_viewport_size({"width": 360, "height": 750})
    page.add_init_script("""
        Object.defineProperty(navigator, 'canShare', {value: data => data.files?.length > 0});
        Object.defineProperty(navigator, 'share', {value: async ({files}) => {
          window.shared = [files[0].type, await files[0].slice(0,4).text(), files.length];
          throw new DOMException('cancel', 'AbortError');
        }});
    """)
    dialog = open_document(page, live_url)
    page.wait_for_function("window.shared !== undefined")
    assert page.evaluate("window.shared") == ["application/pdf", "%PDF", 1]
    expect(dialog).not_to_be_visible()
    doc = page.request.get(live_url + "/api/invoices/7").json()
    assert not doc["active_link"] and not any(e["action"] == "marked_sent" for e in doc["history"])
    expect(page.get_by_role("alert")).to_be_hidden()
    page.get_by_role("button", name="Email or share").click()
    expect(dialog.get_by_role("button", name="Share files via")).to_be_enabled()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")


def test_share_falls_back_to_draft_when_device_rejects_files(page, live_url):
    page.set_viewport_size({"width": 320, "height": 720})
    page.add_init_script("""
      Object.defineProperty(navigator,'canShare',{value: () => true});
      Object.defineProperty(navigator,'share',{value: async () => {
        window.attempts = (window.attempts || 0) + 1;
        throw new DOMException('blocked','NotAllowedError');
      }});
    """)
    calls = []
    page.on("request", lambda request: calls.append(request.url))
    dialog = open_document(page, live_url)
    expect(dialog.get_by_role("alert")).to_contain_text("Choose another option")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("window.attempts") == 1
    dialog.get_by_role("button", name="Share files via").click()
    assert page.evaluate("window.attempts") == 2
    assert calls.count(live_url + "/invoices/7/pdf") == 1
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Download draft").click()
    draft = BytesParser(policy=policy.default).parsebytes(download.value.path().read_bytes())
    assert draft["X-Unsent"] == "1"
    assert [part.get_filename() for part in draft.iter_attachments()] == ["INV-1047.pdf"]
    assert not any(url.endswith(("/send", "/share", "/mark-sent")) for url in calls)


def test_reminder_native_share_uses_latest_letter_and_rejects_stale_balance(page, live_url):
    page.add_init_script("""
      Object.defineProperty(navigator, 'canShare', {value: data => data.files?.length > 0});
      Object.defineProperty(navigator, 'share', {value: async ({files, title}) => {
        window.shared = [title, files[0].name, await files[0].slice(0,4).text(), files.length];
      }});
    """)
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices/7")
    dialog = page.get_by_role("dialog")
    for i in (1, 2):
        page.get_by_role("button", name="Create reminder").click()
        dialog.get_by_role("button", name="Create reminder").click()
        expect(page.locator(".mg-reminders h2")).to_have_text("First reminder" if i == 1 else "Second reminder")
    share = page.get_by_role("button", name="Share reminder")
    share.click()
    page.wait_for_function("window.shared !== undefined")
    assert page.evaluate("window.shared") == ["Second reminder INV-1047", "INV-1047-reminder-2.pdf", "%PDF", 1]
    # Another session changes the amount after the detail page was loaded.
    page.evaluate("window.shared = null")
    assert page.evaluate("async () => (await api('/api/invoices/7/payments','POST',{amount:'5.00'})).totals.paid") == "5.00"
    share.click()
    expect(dialog.get_by_role("alert")).to_contain_text("Refresh the invoice")
    assert page.evaluate("window.shared") is None


def test_list_shares_draft_with_separate_file_and_offers_local_fallback(page, live_url):
    page.add_init_script("""
      window.shared = [];
      Object.defineProperty(navigator, 'canShare', {value: () => !window.disableFileSharing});
      Object.defineProperty(navigator, 'share', {value: async ({files}) => {
        window.shared.push(await Promise.all(files.map(async f => [f.name, await f.slice(0,4).text()])));
      }});
    """)
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices")
    page.evaluate("""async () => {
      const doc = await api('/api/invoices/8');
      const body = new FormData();
      body.append('file', await (await fetch('/invoices/7/pdf')).blob(), 'hours.pdf');
      body.append('append_to_pdf', 'false');
      await api('/api/invoices/8/attachments?version=' + doc.version, 'POST', body);
    }""")
    issued = page.get_by_role("button", name="Share PDF · INV-1047")
    draft = page.get_by_role("button", name="Share PDF · INV-1048")
    for width in (320, 768):
        page.set_viewport_size({"width": width, "height": 740})
        expect(issued).to_be_visible()
        assert issued.evaluate("""el => {
          const share = el.getBoundingClientRect();
          const pdf = el.parentElement.querySelector('a[href$="/pdf"]').getBoundingClientRect();
          return share.top === pdf.top && share.right <= pdf.left && pdf.right <= innerWidth;
        }""")
    draft.click()
    page.wait_for_function("window.shared.length === 1")
    assert page.evaluate("window.shared") == [[["INV-1048.pdf", "%PDF"], ["hours.pdf", "%PDF"]]]
    expect(page.get_by_role("dialog")).to_be_hidden()
    page.evaluate("window.disableFileSharing = true")
    page.set_viewport_size({"width": 320, "height": 740})
    draft.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("hours.pdf")).to_be_visible()
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Download draft").click()
    message = BytesParser(policy=policy.default).parsebytes(download.value.path().read_bytes())
    assert [part.get_filename() for part in message.iter_attachments()] == ["INV-1048.pdf", "hours.pdf"]
    dialog.get_by_role("button", name="Close").click()
    issued.click()
    expect(dialog.get_by_text("INV-1047.pdf")).to_be_visible()
    expect(dialog.get_by_text("hours.pdf")).to_have_count(0)
    assert page.evaluate("window.shared.length") == 1
    assert page.url == live_url + "/invoices"
