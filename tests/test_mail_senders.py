"""Multiple company mailboxes, verified against a local TLS-only SMTP fixture."""
import json

from playwright.sync_api import expect
from test_account_data import delete
from test_backend import app as application  # noqa: F401
from test_backend import issue, register
from test_company_delivery import ADDRESS, HOST, PASSWORD, SETTINGS, connect, due, oid, plan, run, sent
from test_company_delivery import smtp  # noqa: F401
from test_mailbox_templates import connect_mailbox
from test_management import workspace  # noqa: F401
from test_portability import archive, ids

from app import company_smtp
from app.delivery import FollowUp, Mailbox
from app.extensions import db
from app.mail_senders import MailSender
from app.models import Membership

SECOND = "accounts@example.test"
SECRET = "second-mailbox-private"


def connect_both(client, smtp):
    smtp.accounts[SECOND] = SECRET
    assert connect(client).status_code == 303
    assert connect(client, action="add", version=1, address=SECOND, secret=SECRET, port=465).status_code == 303


def test_add_requires_separate_login_and_protects_each_password(application, smtp):
    owner = register(application)
    assert connect(owner).status_code == 303
    add = {"action": "add", "version": 1, "address": SECOND, "secret": SECRET}
    application.config["SMTP_FROM"] = "Notifications <System@example.test>"
    for invalid in ({"address": ADDRESS.upper()}, {"address": "system@example.test"},
                    {"host": "127.0.0.1"}, {"port": "480"}):
        assert connect(owner, **{**add, **invalid}).status_code == 422
    assert smtp.logins == 1
    failure = connect(owner, **add)
    assert failure.status_code == 422 and SECOND in failure.text and SECRET not in failure.text
    with application.app_context():
        assert Mailbox.query.one().version == 1 and MailSender.query.count() == 0
    smtp.accounts[SECOND] = SECRET
    assert connect(owner, **add).status_code == 303
    assert connect(owner, **add).status_code == 409
    assert connect(owner, **{**add, "version": 2}).status_code == 422
    renew = {**add, "action": "renew", "version": 2}
    assert connect(owner, **renew, host="wrong.example.test").status_code == 409
    assert smtp.logins == 3
    smtp.accounts[SECOND] = "changed-app-password"
    assert connect(owner, **renew).status_code == 422
    with application.app_context():
        extra = MailSender.query.one()
        assert Mailbox.query.one().version == 2
        assert company_smtp.vault(extra.organization_id).decrypt(extra.credential.encode()).decode() == SECRET
    assert connect(owner, **{**renew, "secret": smtp.accounts[SECOND]}).status_code == 303
    with application.app_context():
        extra = MailSender.query.one()
        assert Mailbox.query.one().version == 3
        assert company_smtp.vault(extra.organization_id).decrypt(extra.credential.encode()).decode() == smtp.accounts[SECOND]
    assert not smtp.messages


def test_switch_default_preserves_templates_staff_and_scheduled_reminders(application, smtp):
    owner = register(application)
    connect_both(owner, smtp)
    target = f"{SETTINGS}?workspace={oid(owner)}"
    templates = {"action": "templates", "version": 2, "staff": "on", "reminder_subject": "Due {number}"}
    assert owner.post(target, data=templates).status_code == 303
    path, doc = issue(owner)
    sent(owner, path, doc)
    scheduled = plan(owner, path)
    assert owner.post(target, data={"action": "disconnect", "version": 3}).status_code == 409
    change = {"action": "default", "address": SECOND, "version": 3}
    assert owner.post(target, data=change).status_code == 303
    assert owner.post(target, data=change).status_code == 409
    with application.app_context():
        box, extra = Mailbox.query.one(), MailSender.query.one()
        assert box.address == SECOND and box.port == 465 and box.allow_staff and box.version == 4
        assert extra.address == ADDRESS and extra.port == 587
        assert company_smtp.vault(extra.organization_id).decrypt(extra.credential.encode()).decode() == PASSWORD
        assert FollowUp.query.one().next_date.isoformat() == scheduled
    due(application)
    assert run(application) == 1
    message, = smtp.messages
    assert str(message["From"]) == SECOND and smtp.port == 465
    assert str(message["Subject"]) == "Due " + doc["number"]
    assert owner.post(target, data={"action": "remove", "version": 4, "address": SECOND}).status_code == 409
    assert owner.post(target, data={"action": "remove", "version": 4, "address": ADDRESS}).status_code == 303
    assert owner.post(target, data={"action": "disconnect", "version": 5}).status_code == 303
    with application.app_context():
        assert not Mailbox.query.count() and not MailSender.query.count()
        assert FollowUp.query.one().next_date is None


def test_mailbox_isolation_export_and_closure(application, smtp):
    owner = register(application)
    other = register(application, "other@example.test")
    connect_both(owner, smtp)
    assert connect(other).status_code == 303
    assert SECOND not in other.get(SETTINGS).text
    assert connect(other, action="remove", address=SECOND, version=1).status_code == 422
    target = f"{SETTINGS}?workspace={oid(owner)}"
    remove = {"action": "remove", "address": SECOND, "version": 2}
    assert other.post(target, data=remove).status_code == 409
    archive_zip, (company,) = archive(owner)
    exported = json.loads(archive_zip.read(company["folder"] + "Company/company_mail_senders.json"))
    assert exported == [{"organization_id": oid(owner), "address": SECOND, "host": HOST, "port": 465, "sent_host": None}]
    html = owner.get(SETTINGS).text
    user, organization = ids(owner)
    with application.app_context():
        credential = MailSender.query.one().credential
        assert SECRET not in credential and SECRET not in html and credential not in html
        db.session.get(Membership, (user, organization)).role = "editor"
        db.session.commit()
    assert owner.get(SETTINGS).status_code == owner.post(target, data=remove).status_code == 403
    with application.app_context():
        db.session.get(Membership, (user, organization)).role = "owner"
        db.session.commit()
    connect_second = connect(other, action="add", version=1, address=SECOND, secret=SECRET)
    assert connect_second.status_code == 303
    other_id = oid(other)
    assert delete(owner).status_code == 303
    with application.app_context():
        assert Mailbox.query.one().organization_id == MailSender.query.one().organization_id == other_id
    assert not smtp.messages


def test_manage_senders_mobile_browser(workspace, live_url, smtp):
    page = workspace
    smtp.accounts[SECOND] = SECRET
    connect_mailbox(page, live_url)
    add = page.locator(".mail-add")
    add.locator("summary").click()
    add.get_by_label("Email address").fill(SECOND)
    add.get_by_label("Outgoing server").fill(HOST)
    add.get_by_label("App password").fill(SECRET)
    add.get_by_role("button", name="Verify and connect").click()
    accounts = page.locator(".mail-account")
    expect(accounts.locator("h3")).to_have_text([ADDRESS, SECOND])
    page.set_viewport_size({"width": 320, "height": 720})
    for lang in ("de", "fr", "it", "en"):
        page.wait_for_function("typeof api === 'function'")
        page.evaluate("language => api('/api/profile', 'PUT', {language})", lang)
        page.reload()
        accounts.last.locator("summary").first.click()
        add.locator("summary").click()
        assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    accounts.last.get_by_role("button", name="Set as default").click()
    expect(accounts.locator("h3")).to_have_text([SECOND, ADDRESS])
    accounts.last.get_by_text("Manage").click()
    accounts.last.get_by_text("Disconnect").click()
    accounts.last.get_by_role("button", name="Remove this mailbox").click()
    expect(accounts.locator("h3")).to_have_text([SECOND])
    assert not smtp.messages
