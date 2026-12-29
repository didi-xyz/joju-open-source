"""Sharing always requires an explicit send, through the connected company address."""
from email import policy
from email.parser import BytesParser

import pytest
from playwright.sync_api import expect
from test_backend import app as application, issue, register  # noqa: F401
from test_company_delivery import ADDRESS, HOST, PASSWORD, SETTINGS, connect, smtp  # noqa: F401
from test_management import workspace as browser_owner  # noqa: F401


def connect_browser(page, base):
    page.goto(base + SETTINGS)
    page.get_by_label("Email address").fill(ADDRESS)
    page.get_by_label("Outgoing server").fill(HOST)
    page.get_by_label("App password").fill(PASSWORD)
    page.get_by_role("button", name="Verify and connect").click()
    expect(page.get_by_role("heading", name=ADDRESS)).to_be_visible()


@pytest.mark.parametrize("route,number,recipient", [
    ("/invoices", "INV-1047", "marco@alpinelabs.test"),
    ("/customers/2", "INV-1047", "marco@alpinelabs.test"),
    ("/quotes", "QUO-0001", "leon@kern.test"),
])
def test_connected_list_opens_review_before_native_picker(browser_owner, live_url, smtp, route, number, recipient):
    page = browser_owner
    connect_browser(page, live_url)
    page.add_init_script("""
        Object.defineProperty(navigator, 'canShare', {value: () => true});
        Object.defineProperty(navigator, 'share', {value: () => { window.shared=true }});
    """)
    page.set_viewport_size({"width": 375, "height": 812})
    page.goto(live_url + route)
    page.get_by_role("button", name="Send email · " + number).click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text(ADDRESS)
    expect(dialog.get_by_label("To", exact=True)).to_have_value(recipient)
    assert not smtp.messages and not page.evaluate("!!window.shared")
    assert number in dialog.get_by_label("Subject").input_value()
    assert dialog.get_by_label("Message").input_value().strip()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_label("Subject").press("Enter")
    expect(dialog.get_by_label("Message")).to_be_focused()
    assert not smtp.messages
    link = dialog.get_by_role("checkbox")
    assert link.is_checked() == (route == "/quotes")
    dialog.get_by_label("Subject").fill("Your copy · " + number)
    dialog.get_by_label("Message").fill("Hello,\n\nHere is the requested PDF.\n\nBest wishes")
    dialog.get_by_role("button", name="Other sharing options").click()
    expect(dialog.get_by_role("button", name="Share files via")).to_be_visible()
    dialog.get_by_label("Recipient").fill("local-copy@example.test")
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Download draft").click()
    eml = BytesParser(policy=policy.default).parsebytes(download.value.path().read_bytes())
    assert eml["Subject"] == "Your copy · " + number and eml["To"] == "local-copy@example.test"
    assert "requested PDF" in eml.get_body().get_content()
    assert not smtp.messages
    dialog.get_by_role("button", name="Back to email").click()
    expect(dialog.get_by_label("Subject")).to_have_value("Your copy · " + number)
    expect(dialog.get_by_label("To", exact=True)).to_have_value(recipient)
    dialog.get_by_role("button", name="Send now").click()
    expect(dialog).to_be_hidden()
    assert page.url == live_url + route and len(smtp.messages) == 1
    message, = smtp.messages
    assert message["Subject"] == eml["Subject"] and str(message["To"]) == recipient
    assert "requested PDF" in message.get_body().get_content()
    assert ("/shared/" in message.get_body().get_content()) == (route == "/quotes")
    assert [a.get_filename() for a in message.iter_attachments()] == [number + ".pdf"]


def test_prepare_email_requires_finalizing_and_separate_review(browser_owner, live_url, smtp):
    page = browser_owner
    connect_browser(page, live_url)
    page.goto(live_url + "/invoices/8/edit")
    page.get_by_role("button", name="Share", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Prepare email").click()
    expect(dialog.get_by_label("Review email after finalizing")).to_be_checked()
    assert page.request.get(live_url + "/api/invoices/8").json()["state"] == "draft"
    dialog.get_by_role("button", name="Finalize", exact=True).click()
    expect(dialog.get_by_role("button", name="Send now")).to_be_visible()
    to = dialog.get_by_label("To", exact=True)
    expect(to).to_have_value("lena@nordlicht.test")
    to.fill("chosen@example.test")
    issued = page.request.get(live_url + "/api/invoices/8").json()
    assert issued["state"] == "issued" and issued["customer"]["email"] == "lena@nordlicht.test"
    assert not smtp.messages
    dialog.get_by_role("button", name="Cancel").click()
    page.reload()
    expect(page.get_by_role("button", name="Send email", exact=True)).to_be_visible()
    expect(dialog).to_be_hidden()
    assert not smtp.messages


def test_manual_recipient_from_editor_list_customer_and_reminder(browser_owner, live_url, smtp):
    page = browser_owner
    connect_browser(page, live_url)
    page.goto(live_url + "/invoices")
    customer = page.evaluate("""async () => {
        const client = await api('/api/customers', 'POST', {name:'Counter sale'});
        const draft = await api('/api/invoices/8');
        await api('/api/invoices/8', 'PUT', {version:draft.version, customer:client,
          items:[{name:'Consulting', price:'100'}]});
        return client.id;
    }""")
    page.goto(live_url + "/invoices/8/edit")
    page.get_by_role("button", name="Share", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Prepare email").click()
    dialog.get_by_role("button", name="Finalize", exact=True).click()
    to = dialog.get_by_label("To", exact=True)
    send = dialog.get_by_role("button", name="Send now")
    expect(to).to_be_focused()
    expect(to).to_have_value("")
    expect(send).to_be_disabled()
    expect(dialog.get_by_text("Enter an address for this email only.")).to_be_visible()
    to.fill("cancelled@example.test")
    dialog.get_by_role("button", name="Cancel").click()
    assert not smtp.messages

    page.set_viewport_size({"width": 360, "height": 780})
    for route in ("/invoices", f"/customers/{customer}"):
        page.goto(live_url + route)
        page.get_by_role("button", name="Send email · INV-1048").click()
        expect(to).to_be_focused()
        expect(to).to_have_value("")
        expect(send).to_be_disabled()
        expect(dialog.get_by_role("button", name="Use saved address")).to_be_hidden()
        dialog.get_by_role("button", name="Cancel").click()

    page.goto(live_url + "/invoices/8")
    for action, address in (("Send email", "buyer@example.test"), ("Email reminder", "accounts@example.test")):
        if smtp.messages:
            page.get_by_role("button", name="Create reminder").click()
            dialog.get_by_role("button", name="Create reminder").click()
        page.get_by_role("button", name=action, exact=True).click()
        expect(to).to_be_focused()
        expect(to).to_have_value("")
        expect(send).to_be_disabled()
        to.fill(address)
        expect(send).to_be_enabled()
        to.press("Enter")
        expect(dialog.get_by_label("Subject")).to_be_focused()
        send.click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_text("Email sent", exact=True).first).to_be_visible()
        assert str(smtp.messages[-1]["To"]) == address
        assert not page.request.get(live_url + "/api/invoices/8").json()["customer"].get("email")
        assert not page.request.get(live_url + f"/api/customers/{customer}").json().get("email")
    assert len(smtp.messages) == 2
    assert [next(msg.iter_attachments()).get_filename() for msg in smtp.messages] == [
        "INV-1048.pdf", "INV-1048-reminder-1.pdf"]


def test_reminder_mailbox_uses_latest_pdf_and_no_link(browser_owner, live_url, smtp):
    page = browser_owner
    connect_browser(page, live_url)
    page.goto(live_url + "/invoices/2")
    page.get_by_role("button", name="Create reminder").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Create reminder").click()
    page.get_by_role("button", name="Email reminder").click()
    expect(dialog.get_by_label("Subject")).to_have_value("First reminder INV-1042")
    expect(dialog.get_by_role("checkbox")).to_have_count(0)
    dialog.get_by_role("button", name="Send now").click()
    expect(page.get_by_text("Email sent", exact=True).first).to_be_visible()
    message, = smtp.messages
    assert "/shared/" not in message.get_body().get_content()
    assert [a.get_filename() for a in message.iter_attachments()] == ["INV-1042-reminder-1.pdf"]


def test_review_checks_sender_and_last_submission(application, smtp):
    owner = register(application)
    path, doc = issue(owner)
    assert connect(owner).status_code == 303
    route = path + "/delivery"
    payload = dict(version=doc["version"], expected_sender=ADDRESS, last_delivery_id=0, request_id="unique-request-1")
    assert owner.post(route, json={**payload, "expected_sender": "old@example.test"}).status_code == 409
    assert not smtp.messages
    smtp.reject = True
    first = owner.post(route, json=payload)
    assert first.json["status"] == "failed"
    assert owner.post(route, json=payload).json == first.json
    stale = {**payload, "request_id": "unique-request-2"}
    assert owner.post(route, json=stale).status_code == 409
    assert len(smtp.messages) == 1
    smtp.reject = False
    assert owner.post(route, json={**stale, "last_delivery_id": first.json["id"]}).json["status"] == "accepted"
    assert len(smtp.messages) == 2


def test_local_review_does_not_send_or_share_between_companies(application, smtp):
    owner = register(application)
    path, doc = issue(owner)
    result = owner.get(path + "/email-text")
    assert result.status_code == 200
    assert result.json["version"] == doc["version"]
    assert doc["number"] in result.json["subject"] and result.json["body"]
    assert register(application, "outside@example.test").get(path + "/email-text").status_code == 404
    assert not smtp.messages and owner.get(path).json["delivery_status"] == "unsent"
