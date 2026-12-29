"""Address selection, private previews and automation through real local TLS SMTP."""
from email import policy
from email.parser import BytesParser

from playwright.sync_api import expect

from app.delivery import Delivery
from app.models import PublicLink
from test_backend import app as application, draft, issue, register  # noqa: F401
from test_company_delivery import ADDRESS, HOST, PASSWORD, connect, smtp  # noqa: F401
from test_management import workspace as browser_owner  # noqa: F401
from test_share_email import connect_browser
from test_workspace_api import PREFIX, permit

SECOND = "office@example.test"
SECRET = "office-only-credential"
COPY = "payables@example.test"


def test_review_send_and_replay_with_a_different_mailbox(application, smtp):
    owner = register(application)
    auth, _ = permit(owner)
    client = application.test_client()
    senders = PREFIX + "/email/senders"
    assert client.get(senders, headers=auth).json == dict(connected=False, default_sender=None, senders=[])
    assert connect(owner).status_code == 303
    smtp.accounts[SECOND] = SECRET
    assert connect(owner, action="add", version=1, address=SECOND, secret=SECRET).status_code == 303
    assert client.get(senders, headers=auth).json == dict(connected=True, default_sender=ADDRESS, senders=[ADDRESS, SECOND])
    # Only the alternate SMTP login works from here on.
    del smtp.accounts[ADDRESS]
    url, doc = issue(owner)
    path = PREFIX + url[4:] + "/delivery"
    state = client.get(path, headers=auth).json
    assert state["senders"] == [ADDRESS, SECOND] and state["last_delivery_id"] == 0
    options = dict(version=doc["version"], recipient=COPY, sender=SECOND, last_delivery_id=0,
                   link=True, subject="Billing copy", body="Hello,\n\nYour requested copy.")
    logins = smtp.logins
    check = client.post(path + "/preview", headers=auth, json=options)
    assert check.status_code == 200, check.text
    review = check.json
    file, = review.pop("attachments")
    assert review == options and file["name"] == doc["number"] + ".pdf"
    assert file["content_type"] == "application/pdf" and file["size"] > 1000
    assert smtp.logins == logins and not smtp.messages
    with application.app_context():
        assert PublicLink.query.count() == Delivery.query.count() == 0
    assert owner.get(url).json["delivery_status"] == "unsent"
    result = client.post(path, headers=auth, json=options)
    assert result.status_code == 200 and result.json["status"] == "accepted", result.text
    assert result.json["recipient"] == COPY and result.json["sender"] == SECOND
    assert client.post(path, headers=auth, json=options).json == result.json
    for change in (dict(sender=ADDRESS), dict(recipient=ADDRESS)):
        assert client.post(path, headers=auth, json=options | change).status_code == 409
    message, = smtp.messages
    assert str(message["To"]) == COPY and str(message["From"]) == SECOND
    assert "/shared/" in message.get_body().get_content()
    assert next(message.iter_attachments()).get_filename() == file["name"]
    assert owner.get(url).json["customer"] == doc["customer"]
    state = client.get(path, headers=auth).json
    assert state["sender"] == ADDRESS and state["recipient"] == doc["customer"]["email"]
    assert state["last_delivery_id"] == result.json["id"]
    assert client.post(path + "/preview", headers=auth, json=options | {"version": state["version"]}).status_code == 409


def test_missing_customer_email_and_foreign_sender(application, smtp):
    owner = register(application)
    auth, _ = permit(owner)
    client = application.test_client()
    assert connect(owner).status_code == 303
    other = register(application, "second@example.test")
    smtp.accounts[SECOND] = SECRET
    assert connect(other, address=SECOND, secret=SECRET).status_code == 303
    doc = draft(owner)
    url = f'/api/invoices/{doc["id"]}'
    edited = owner.put(url, json={"version": doc["version"], "customer": {"name": "Store"},
                                  "items": [{"name": "Consulting", "price": "210"}]})
    issued = owner.post(url + "/issue", json={"version": edited.json["version"]}).json
    path = PREFIX + url[4:] + "/delivery"
    assert client.get(path, headers=auth).json["recipient"] == ""
    version = issued["version"]
    logins = smtp.logins
    for extra in ({}, {"recipient": None}, {"recipient": ""}, {"recipient": ["a@example.test"]},
                  {"recipient": COPY + "\r\nBcc: attacker@example.test"}, {"recipient": COPY + ",a@example.test"},
                  {"recipient": COPY, "sender": SECOND}, {"recipient": COPY, "sender": None},
                  {"recipient": COPY, "last_delivery_id": False}, {"recipient": COPY, "host": HOST}):
        for target in (path + "/preview", path):
            response = client.post(target, headers=auth, json={"version": version, **extra})
            assert response.status_code == 422, response.text
    assert smtp.logins == logins and not smtp.messages
    sent = client.post(path, headers=auth, json=dict(version=version, recipient=COPY, link=False))
    assert sent.json["status"] == "accepted"
    assert str(smtp.messages[0]["To"]) == COPY
    assert not owner.get(url).json["customer"].get("email")
    assert other.get("/api/email/deliveries").json["items"] == []
    assert other.get(url + "/delivery").status_code == 404


def test_local_drafts_reminder_preview_and_delivery_ledger(application, smtp):
    owner = register(application)
    auth, _ = permit(owner)
    client = application.test_client()
    url, doc = issue(owner)
    path = PREFIX + url[4:]
    ledger = PREFIX + "/email/deliveries"
    for bad in ({}, {"version": doc["version"], "recipient": COPY}):
        assert client.post(path + "/email-draft", headers=auth, json=bad).status_code == 422
    local = client.post(path + "/email-draft", headers=auth, json=dict(version=doc["version"], email=COPY))
    assert local.mimetype == "message/rfc822", local.status_code
    draft_message = BytesParser(policy=policy.default).parsebytes(local.data)
    assert draft_message["To"] == COPY and draft_message["X-Unsent"] == "1"
    assert next(draft_message.iter_attachments()).get_filename() == doc["number"] + ".pdf"
    assert not smtp.messages and not smtp.logins
    assert connect(owner).status_code == 303
    first = client.post(path + "/delivery", headers=auth, json=dict(version=doc["version"], link=False)).json
    assert first["status"] == "accepted"
    letter = owner.post(url + "/reminders", json=dict(level=1, version=owner.get(url).json["version"]))
    rid = letter.json["history"][0]["id"]
    version = owner.get(url).json["version"]
    local = client.post(f"{path}/reminders/{rid}/email-draft", headers=auth, json=dict(version=version))
    assert local.mimetype == "message/rfc822", local.status_code
    options = dict(version=version, reminder_id=rid, recipient=COPY, last_delivery_id=first["id"])
    preview = client.post(path + "/delivery/preview", headers=auth, json=options).json
    assert preview["attachments"][0]["name"].endswith("-reminder-1.pdf") and not preview["link"]
    assert len(smtp.messages) == 1
    second = client.post(path + "/delivery", headers={**auth, "Idempotency-Key": "reminder-001"}, json=options).json
    assert second["status"] == "accepted" and second["reminder_id"] == rid
    assert str(smtp.messages[-1]["To"]) == COPY and len(smtp.messages) == 2
    assert client.get(ledger + "?limit=1", headers=auth).json == dict(items=[first], next_after_id=first["id"])
    page = client.get(ledger, headers=auth, query_string=dict(status="accepted", invoice_id=doc["id"], after_id=first["id"]))
    assert page.json == dict(items=[second], next_after_id=None)
    assert client.get(ledger + "?status=failed", headers=auth).json["items"] == []
    for query in ("status=success", "limit=0", "limit=101", "after_id=-1", "other=1"):
        assert client.get(ledger + "?" + query, headers=auth).status_code == 422


def test_switch_sender_restore_recipient_and_send_on_mobile(browser_owner, live_url, smtp):
    page = browser_owner
    connect_browser(page, live_url)
    smtp.accounts[SECOND] = SECRET
    page.get_by_text("Add mailbox", exact=True).click()
    add = page.locator("details").filter(has_text="Add mailbox")
    add.get_by_label("Email address").fill(SECOND)
    add.get_by_label("Outgoing server").fill(HOST)
    add.get_by_label("App password").fill(SECRET)
    add.get_by_role("button", name="Verify and connect").click()
    expect(page.get_by_text(SECOND, exact=True).first).to_be_visible()
    page.set_viewport_size({"width": 360, "height": 790})
    page.goto(live_url + "/invoices/7")
    page.get_by_role("button", name="Send email", exact=True).click()
    dialog = page.get_by_role("dialog")
    sender = dialog.get_by_role("combobox", name="From")
    recipient = dialog.get_by_label("To", exact=True)
    expect(sender).to_have_value(ADDRESS)
    expect(recipient).to_have_value("marco@alpinelabs.test")
    sender.select_option(SECOND)
    recipient.fill(COPY)
    dialog.get_by_role("button", name="Use saved address").click()
    expect(recipient).to_have_value("marco@alpinelabs.test")
    recipient.fill("bad")
    dialog.get_by_role("button", name="Send now").click()
    assert not smtp.messages
    recipient.fill(COPY)
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_text("Cc / Bcc", exact=True).click()
    dialog.locator("input[name=cc]").fill("team@example.test")
    dialog.locator("input[name=bcc]").fill("hidden@example.test")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="Send now").click()
    expect(page.get_by_text("Email sent", exact=True).first).to_be_visible()
    message, = smtp.messages
    assert str(message["To"]) == COPY and str(message["From"]) == SECOND
    assert str(message["Cc"]) == "team@example.test" and b"hidden@example.test" not in message.as_bytes()
    defaults = page.request.get(live_url + "/api/invoices/7/delivery").json()
    assert defaults["recipient"] == "marco@alpinelabs.test" and defaults["sender"] == ADDRESS
