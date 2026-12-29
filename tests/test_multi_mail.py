"""No external mailboxes. Exercise real SMTP and IMAP over loopback TLS."""
from email import policy
from email.parser import BytesParser
import re
import socket
import socketserver
import ssl
from threading import Thread
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect
from test_backend import app, issue, register  # noqa: F401
from test_company_delivery import ADDRESS, HOST, PASSWORD, certificate, connect, smtp  # noqa: F401
from test_management import workspace as browser_owner  # noqa: F401
from test_share_email import connect_browser

from app import sent_mail
from app.delivery import Mailbox


class Imap(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        with self.server.context.wrap_socket(self.request, server_side=True) as conn:
            conn.sendall(b"* OK ready\r\n")
            fp = conn.makefile("rb")
            while line := fp.readline():
                tag, command, *_ = line.split()
                self.server.commands.append(command)
                if command == b"CAPABILITY":
                    conn.sendall(b"* CAPABILITY IMAP4rev1\r\n")
                elif command == b"LOGIN":
                    if ADDRESS.encode() not in line or PASSWORD.encode() not in line:
                        conn.sendall(tag + b" NO invalid\r\n")
                        continue
                elif command == b"LIST":
                    conn.sendall(b'* LIST (\\HasNoChildren) "/" INBOX\r\n'
                                 b'* LIST (\\Sent \\HasNoChildren) "/" "Messages envoyes"\r\n')
                elif command == b"APPEND":
                    assert b'"Messages envoyes" (\\Seen)' in line
                    size = int(re.search(rb"\{(\d+)}", line)[1])
                    conn.sendall(b"+ go\r\n")
                    data = fp.read(size)
                    assert fp.readline() == b"\r\n"
                    if self.server.full:
                        conn.sendall(tag + b" NO quota\r\n")
                        continue
                    self.server.copies.append(BytesParser(policy=policy.default).parsebytes(data))
                elif command == b"LOGOUT":
                    conn.sendall(b"* BYE\r\n" + tag + b" OK logout\r\n")
                    break
                else:
                    raise AssertionError(command)
                conn.sendall(tag + b" OK done\r\n")


@pytest.fixture
def imap(smtp, tmp_path, monkeypatch):
    folder = tmp_path / "imap"
    folder.mkdir()
    context, ca = certificate(folder)
    with socketserver.TCPServer(("127.0.0.1", 0), Imap) as server:
        server.context, server.full, server.commands, server.copies = context, False, [], []

        def dial(target, timeout):
            assert target == (smtp.answers[0], 993)
            return socket.create_connection(server.server_address, timeout)

        monkeypatch.setattr(sent_mail, "socket", SimpleNamespace(create_connection=dial))
        monkeypatch.setattr(sent_mail, "ssl", SimpleNamespace(
            create_default_context=lambda: ssl.create_default_context(cafile=ca), TLSVersion=ssl.TLSVersion))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def test_sent_copy_and_history(app, smtp, imap):
    owner = register(app)
    assert connect(owner).status_code == 303
    assert connect(owner, action="sent_on", version=1, sent_host="wrong.example.test").status_code == 422
    assert not imap.commands
    smtp.answers = ["127.0.0.1"]
    assert connect(owner, action="sent_on", version=1, sent_host=HOST).status_code == 422
    assert not imap.commands
    smtp.answers = ["93.184.216.34"]
    assert connect(owner, action="sent_on", version=1, sent_host=HOST).status_code == 303
    assert not imap.copies
    url, doc = issue(owner)
    route = url + "/delivery"
    data = dict(version=doc["version"], subject="Quarterly work", additional_to=["finance@example.test"],
                cc=["a@example.test", "b@example.test"], bcc=["x@example.test", "y@example.test"], link=False)
    preview = owner.post(route + "/preview", json=data)
    assert preview.json["additional_to"] == data["additional_to"] and not imap.copies
    data["request_id"] = "new-send-1234"
    send = owner.post(route, json=data)
    assert send.status_code == 200 and send.json["sent_copy"] == "saved", send.text
    assert owner.post(route, json=data).json == send.json
    original, = smtp.messages
    saved, = imap.copies
    assert saved["Message-ID"] == original["Message-ID"]
    assert str(original["To"]) == "alex@example.test, finance@example.test"
    assert str(original["Cc"]) == ", ".join(data["cc"])
    assert original["Bcc"] is None and str(saved["Bcc"]) == ", ".join(data["bcc"])
    assert next(saved.iter_attachments()).get_payload(decode=True) == next(original.iter_attachments()).get_payload(decode=True)
    assert len([line for line in smtp.envelopes if line.upper().startswith("RCPT")]) == 6
    assert owner.get(route).json["history"] == [send.json]
    assert "finance@example.test" in owner.get("/settings/email").text
    assert not set(imap.commands) - {b"CAPABILITY", b"LOGIN", b"LIST", b"APPEND", b"LOGOUT"}
    imap.full = True
    data.update(version=owner.get(url).json["version"], request_id="second-attempt")
    result = owner.post(route, json=data).json
    assert result["status"] == "accepted" and result["sent_copy"] == "unconfirmed"
    assert owner.post(route, json=data).json == result and len(smtp.messages) == 2
    assert connect(owner, action="sent_off", version=2).status_code == 303
    with app.app_context():
        box = Mailbox.query.one()
        assert box.sent_host is box.sent_credential is None


def test_multi_to_rejections_and_validation(app, smtp, imap):
    owner = register(app)
    assert connect(owner).status_code == 303
    assert connect(owner, action="sent_on", version=1, sent_host=HOST, sent_secret=PASSWORD).status_code == 303
    with app.app_context():
        assert PASSWORD not in Mailbox.query.one().sent_credential
    url, doc = issue(owner)
    route = url + "/delivery"
    data = dict(version=doc["version"], request_id="new-send-1234", link=False)
    for extra in (["Alex@example.test"], ["x\r\n@example.test"], [None], "other@example.test",
                  ["a@example.test"], [f"{i}@example.test" for i in range(10)]):
        result = owner.post(route, json=dict(data, additional_to=extra, bcc=["a@example.test"]))
        assert result.status_code == 422, result.text
    assert not smtp.messages and not imap.copies
    smtp.refused = b"alex@example.test"
    result = owner.post(route, json=data).json
    assert result["status"] == "failed" and not imap.copies
    result = owner.post(route, json=dict(data, request_id="multi-1234", additional_to=["two@example.test"])).json
    assert result["status"] == "partial" and result["sent_copy"] == "saved"
    assert owner.get(url).json["delivery_status"] == "sent"


def test_folder_choice():
    assert sent_mail.trusted_host("asmtp.mail.hostpoint.ch") == "imap.mail.hostpoint.ch"
    assert sent_mail._sent_folder([b'() "." "INBOX.Sent"']) == '"INBOX.Sent"'
    with pytest.raises(ValueError):
        sent_mail._sent_folder([b'() "/" "Sent"', b'() "/" "Sent Items"'])
    with pytest.raises(ValueError):
        sent_mail._sent_folder([b'(\\Sent) "/" "Sent\r\ninjected"'])


@pytest.mark.parametrize("width", [375, 1366])
def test_multiple_addresses_browser(browser_owner, live_url, smtp, imap, width):
    page = browser_owner
    page.set_viewport_size({"width": width, "height": 810})
    connect_browser(page, live_url)
    page.get_by_text("Manage", exact=True).first.click()
    page.get_by_text("Save a copy in Sent").click()
    page.get_by_role("button", name="Verify and enable").click()
    expect(page.get_by_text("Sent copies enabled", exact=False)).to_be_visible()
    page.goto(live_url + "/invoices/7")
    dialog = page.get_by_role("dialog")
    page.get_by_role("button", name="Send email", exact=True).click()
    dialog.get_by_label("To", exact=True).fill("one@example.test; two@example.test")
    dialog.get_by_role("button", name="Remove two@example.test").click()
    expect(dialog.get_by_label("To", exact=True)).to_have_value("one@example.test")
    dialog.get_by_label("To", exact=True).fill("one@example.test; two@example.test")
    dialog.get_by_text("Cc / Bcc", exact=True).click()
    dialog.locator("[name=cc]").fill("team@example.test,ct@example.test")
    dialog.locator("[name=bcc]").fill("TEAM@example.test;private@example.test")
    button = dialog.get_by_role("button", name="Send now")
    button.click()
    expect(dialog.get_by_text("Enter each address only once.")).to_be_in_viewport()
    assert not smtp.messages
    dialog.locator("[name=bcc]").fill("hidden@example.test;private@example.test")
    button.click()
    history = page.locator("#email-history")
    expect(history).to_contain_text("Copy saved in Sent")
    expect(history).to_contain_text("one@example.test, two@example.test")
    expect(history).to_contain_text("hidden@example.test, private@example.test")
    expect(history.locator("time")).to_contain_text(re.compile(r"\d\d:\d\d CE?S?T"))
    assert history.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="Send email", exact=True).click()
    expect(dialog.locator(".mg-mail-previous")).to_contain_text("hidden@example.test")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
