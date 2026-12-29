"""Real local SMTP protocol over TLS. No external DNS, mailbox or delivery."""

import re
import socket
import socketserver
import ssl
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from hashlib import sha256
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from cryptography import x509
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from playwright.sync_api import expect
from test_backend import app as application  # noqa: F401
from test_backend import draft, issue, register
from test_management import workspace as browser_owner  # noqa: F401

from app import company_smtp
from app.automations import AutomationSettings
from app.delivery import Delivery, FollowUp, Mailbox, run_followups
from app.extensions import db
from app.i18n import business_today
from app.models import AuditEvent, InvoiceReminder, Membership, PublicLink, User

HOST = "mail.example.test"
ADDRESS = "billing@example.test"
PASSWORD = "private-sandbox-inbox"
SETTINGS = "/settings/email"


def certificate(path):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256()))
    chain = path / "local.pem"
    material = path / "key.pem"
    chain.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    material.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(chain, material)
    return tls, chain


class Submission(socketserver.BaseRequestHandler):
    def handle(self):
        server = self.server
        conn = self.request
        conn.settimeout(7)
        try:
            if server.port == 465:
                conn = server.tls.wrap_socket(conn, server_side=True)
            source = conn.makefile("rb")
            conn.sendall(b"220 mail.example.test ready\r\n")
            authorized = False
            while line := source.readline():
                command = line.split()[0].upper()
                if command == b"EHLO":
                    features = b"AUTH PLAIN" if isinstance(conn, ssl.SSLSocket) else b"STARTTLS"
                    conn.sendall(b"250-hello\r\n" + (b"250-DSN\r\n" if server.dsn else b"") + b"250 " + features + b"\r\n")
                elif command == b"STARTTLS":
                    if server.refuse_tls:
                        conn.sendall(b"454 unavailable\r\n")
                        return
                    conn.sendall(b"220 start TLS\r\n")
                    source.close()
                    conn = server.tls.wrap_socket(conn, server_side=True)
                    source = conn.makefile("rb")
                elif command == b"AUTH":
                    if not isinstance(conn, ssl.SSLSocket):
                        server.cleartext = True
                        return
                    server.logins += 1
                    if server.pre_authorized:
                        conn.sendall(b"503 Already authenticated\r\n")
                        continue
                    authorized = any(b64decode(line.split()[2]) == f"\0{user}\0{secret}".encode()
                                     for user, secret in server.accounts.items())
                    conn.sendall(b"235 OK\r\n" if authorized else b"535 invalid\r\n")
                elif not authorized:
                    conn.sendall(b"530 authenticate\r\n")
                elif command in (b"MAIL", b"RCPT"):
                    server.envelopes.append(line.decode("ascii").strip())
                    rejected = command == b"RCPT" and server.refused and server.refused in line
                    conn.sendall(b"550 unavailable\r\n" if rejected else b"250 OK\r\n")
                elif command == b"DATA":
                    conn.sendall(b"354 send data\r\n")
                    parts = []
                    while chunk := source.readline():
                        if chunk == b".\r\n":
                            break
                        parts.append(chunk[1:] if chunk.startswith(b"..") else chunk)
                    server.messages.append(BytesParser(policy=policy.default).parsebytes(b"".join(parts)))
                    if server.drop:
                        return
                    conn.sendall(b"550 refused\r\n" if server.reject else b"250 OK\r\n")
                else:
                    conn.sendall(b"250 OK\r\n")
        except ssl.SSLError:
            pass  # The hostname mismatch case must fail before AUTH.
        finally:
            conn.close()


@pytest.fixture
def smtp(monkeypatch, tmp_path):
    tls, chain = certificate(tmp_path)
    with socketserver.TCPServer(("127.0.0.1", 0), Submission) as server:
        server.tls, server.port = tls, 587
        server.logins, server.messages = 0, []
        server.dsn, server.envelopes, server.refused = False, [], None
        server.accounts = {ADDRESS: PASSWORD}
        server.reject = server.drop = server.cleartext = server.refuse_tls = server.pre_authorized = False
        server.answers = ["93.184.216.34"]

        def resolve(host, port, **kwargs):
            assert host in {HOST + ".", "wrong.example.test."} and port is None
            return [(None, None, None, None, (ip, 0)) for ip in server.answers]

        def connect(target, timeout):
            address, server.port = target
            assert address == server.answers[0] and server.port in (465, 587)
            return socket.create_connection(server.server_address, timeout)

        # Keep the real smtplib client, TLS validation and hostname pinning.
        # Only our fixture's local socket and self-signed certificate are reachable.
        monkeypatch.setattr(company_smtp, "socket", SimpleNamespace(
            AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM, getaddrinfo=resolve, create_connection=connect,
        ))
        monkeypatch.setattr(company_smtp, "ssl", SimpleNamespace(
            create_default_context=lambda: ssl.create_default_context(cafile=chain), TLSVersion=ssl.TLSVersion,
        ))
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()
            assert not server.cleartext


def oid(client):
    with client.session_transaction() as state:
        return state["organization_id"]


def connect(client, **changes):
    return client.post(f"{SETTINGS}?workspace={oid(client)}", data={
        "action": "connect", "version": 0, "host": HOST,
        "port": "587", "address": ADDRESS, "secret": PASSWORD, **changes,
    })


def sent(client, path, doc):
    row = client.post(path + "/mark-sent", json={"version": doc["version"]})
    assert row.status_code == 200
    return row.json


def plan(client, path, last=2):
    result = client.post(path + "/followup", json={
        "version": client.get(path).json["version"], "days": 2, "last_level": last,
    })
    assert result.status_code == 200, result.data
    return result.json["next_date"]


def due(app):
    with app.app_context():
        FollowUp.query.update({"next_date": business_today()})
        db.session.commit()


def run(app):
    with app.app_context():
        return run_followups()


def test_connection_requires_safe_tls_and_protects_the_secret(application, smtp):
    client = register(application)
    assert client.post(SETTINGS, data={"action": "connect"}).status_code == 409
    application.config["SMTP_FROM"] = "Notifications <System@example.test>"
    for settings in ({"address": "system@example.test"}, {"host": "127.0.0.1"}, {"host": "mail.internal"},
                     {"host": "wrong.example.test"}, {"port": "480"}, {"host": "http://smtp.test/"}):
        assert connect(client, **settings).status_code == 422
    smtp.refuse_tls = True
    assert connect(client).status_code == 422
    smtp.refuse_tls = False
    for private in ("127.0.0.1", "10.0.0.4", "169.254.169.254", "168.63.129.16", "224.0.0.1"):
        smtp.answers.append(private)
        assert connect(client).status_code == 422
        smtp.answers.pop()
    assert not smtp.logins
    smtp.pre_authorized = True
    assert connect(client).status_code == 422
    smtp.pre_authorized = False
    assert connect(client, secret="incorrect").status_code == 422
    assert connect(client, port="465").status_code == 303
    assert not smtp.messages and smtp.logins == 3
    page = client.get(SETTINGS)
    assert ADDRESS in page.text and PASSWORD not in page.text
    with application.app_context():
        row = Mailbox.query.one()
        assert PASSWORD not in row.credential and row.credential not in page.text
        assert company_smtp.vault(row.organization_id).decrypt(row.credential.encode()).decode() == PASSWORD
        with pytest.raises(InvalidToken):
            company_smtp.vault(row.organization_id + 1).decrypt(row.credential.encode())
        assert all(PASSWORD not in str(event.details) for event in AuditEvent.query)


def test_template_delivery_replay_and_workspace_boundaries(application, smtp):
    owner = register(application)
    path, row = issue(owner)
    endpoint = path + "/delivery"
    assert owner.get(endpoint).status_code == 409
    assert connect(owner).status_code == 303
    templates = {
        "version": 1, "action": "templates", "invoice_subject": "{title} {number} · {company}",
        "invoice_body": "Hello {customer}, your balance is {balance}.",
    }
    target = f"{SETTINGS}?workspace={oid(owner)}"
    assert owner.post(target, data=templates).status_code == 303
    assert owner.post(target, data=templates).status_code == 409
    preview = owner.get(endpoint).json
    assert preview["sender"] == ADDRESS and preview["recipient"] == row["customer"]["email"]
    assert preview["subject"] == "Invoice 0001 · Examples" and "CHF 108.10" in preview["body"]
    data = {"version": row["version"], "request_id": "my-delivery-001"}
    for bad in ({"subject": "Invoice\nBcc: attacker@example.test"}, {"recipient": "x@example.test,y@example.test"},
                {"sender": "unconnected@example.test"}, {"request_id": ""}, {"link": "true"}):
        assert owner.post(endpoint, json={**data, **bad}).status_code == 422
    assert not smtp.messages
    result = owner.post(endpoint, json=data)
    assert result.status_code == 200 and result.json["status"] == "accepted"
    assert owner.post(endpoint, json=data).json == result.json
    assert owner.post(endpoint, json={**data, "link": False}).status_code == 409
    message, = smtp.messages
    assert str(message["From"]) == ADDRESS and str(message["To"]) == preview["recipient"]
    assert str(message["Subject"]) == preview["subject"] and not message.get("X-Unsent")
    attachment, = message.iter_attachments()
    assert attachment.get_filename() == row["number"] + ".pdf"
    assert attachment.get_payload(decode=True).startswith(b"%PDF")
    body = message.get_body().get_content()
    assert message.get_body()["Content-Transfer-Encoding"] == "quoted-printable"
    assert preview["body"] in body and "/shared/" in body
    assert owner.get(endpoint).json["history"] == [result.json]
    assert owner.get(path).json["delivery_status"] == "sent"
    outside = register(application, "outsider@example.test")
    assert outside.get(endpoint).status_code == outside.post(endpoint, json=data).status_code == 404
    assert ADDRESS not in outside.get(SETTINGS).text
    with application.app_context():
        db.session.get(Membership, (1, 1)).role = "editor"
        db.session.commit()
    assert owner.get(SETTINGS).status_code == owner.post(endpoint, json=data).status_code == 403
    with application.app_context():
        Mailbox.query.one().allow_staff = True
        db.session.commit()
    assert owner.get(endpoint).status_code == 200
    assert owner.post(path + "/followup", json={}).status_code == 403
    assert len(smtp.messages) == 1


def test_update_mail_password_and_validate_templates_without_loss(application, smtp):
    owner = register(application)
    target = f"{SETTINGS}?workspace={oid(owner)}"
    failure = connect(owner, port="465", secret="invalid-login-token")
    assert failure.status_code == 422 and "provider rejected the login" in failure.text
    assert HOST in failure.text and ADDRESS in failure.text and "invalid-login-token" not in failure.text
    assert connect(owner).status_code == 303
    templates = {"version": 1, "action": "templates", "invoice_subject": "{title} {number}", "staff": "on"}
    for invalid in ("Hello {costumer}", "{company", "{customer}" * 40):
        bad = owner.post(target, data={**templates, "quote_body": invalid})
        assert bad.status_code == 422 and "Check the templates" in bad.text and invalid in bad.text
    assert owner.post(target, data=templates).status_code == 303
    path, invoice = issue(owner)
    sent(owner, path, invoice)
    scheduled = plan(owner, path)
    with application.app_context():
        credential = Mailbox.query.one().credential
    updated = {"action": "renew", "version": 2, "host": HOST, "address": ADDRESS, "secret": PASSWORD}
    count = smtp.logins
    assert owner.post(target, data={**updated, "host": "wrong.example.test"}).status_code == 409
    assert smtp.logins == count
    bad = owner.post(target, data={**updated, "secret": "invalid-login-token"})
    assert bad.status_code == 422 and "invalid-login-token" not in bad.text
    with application.app_context():
        assert Mailbox.query.one().credential == credential
    assert owner.post(target, data=updated).status_code == 303
    assert owner.post(target, data=updated).status_code == 409
    with application.app_context():
        box = Mailbox.query.one()
        assert box.credential != credential and box.version == 3 and box.allow_staff
        assert box.templates["invoice"]["subject"] == templates["invoice_subject"]
        assert FollowUp.query.one().next_date.isoformat() == scheduled
    screen = owner.get(SETTINGS)
    assert invoice["number"] in screen.text and invoice["customer"]["name"] in screen.text
    assert not smtp.messages


@pytest.mark.parametrize("failure,expected", [("reject", "failed"), ("drop", "unknown")])
def test_failure_and_lost_confirmation_are_not_retried(application, smtp, failure, expected):
    owner = register(application)
    path, doc = issue(owner)
    assert connect(owner).status_code == 303
    setattr(smtp, failure, True)
    payload = {"version": doc["version"], "request_id": "delivery-error"}
    for _ in range(2):
        result = owner.post(path + "/delivery", json=payload)
        assert result.status_code == 200 and result.json["status"] == expected
    assert len(smtp.messages) == 1
    assert owner.get(path).json["delivery_status"] == "unsent"
    with application.app_context():
        assert Delivery.query.one().status == expected
        if expected == "failed":
            assert not PublicLink.query.filter_by(revoked=False).count()


def test_reminders_use_latest_balance_and_stop_on_payment(application, smtp):
    owner = register(application)
    path, doc = issue(owner)
    assert connect(owner).status_code == 303
    assert owner.post(path + "/followup", json={"version": doc["version"], "days": 3}).status_code == 409
    sent(owner, path, doc)
    public = urlsplit(owner.post(path + "/share").json["url"]).path
    assert application.test_client().get(public).status_code == 200
    assert plan(owner, path) == (business_today() + timedelta(days=32)).isoformat()
    assert run(application) == 0
    due(application)
    assert owner.post(path + "/payments", json={"amount": "8.10"}).status_code == 200
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(run, [application, application])) == 1
    assert run(application) == 0 and len(smtp.messages) == 1
    assert "-reminder-1.pdf" in next(smtp.messages[0].iter_attachments()).get_filename()
    assert "/shared/" not in smtp.messages[0].get_body().get_content()
    with application.app_context():
        first = InvoiceReminder.query.one()
        assert first.fee == 0 and str(first.received).startswith("8.10")
        assert FollowUp.query.one().next_date == first.due_date + timedelta(days=2)
        assert FollowUp.query.one().level == 2
    current = owner.get(path).json
    assert current["totals"]["balance"] == "100.00" and current["delivery_status"] == "viewed"
    assert owner.post(path + "/payments", json={"amount": "100"}).status_code == 200
    due(application)
    assert run(application) == 0 and len(smtp.messages) == 1
    with application.app_context():
        assert InvoiceReminder.query.count() == 1 and FollowUp.query.one().next_date is None


@pytest.mark.parametrize("stop", ["disabled", "pause", "archive", "disconnect", "manual", "failure"])
def test_reminders_stop_safely(application, smtp, stop):
    owner = register(application)
    path, doc = issue(owner)
    assert connect(owner).status_code == 303
    row = sent(owner, path, doc)
    plan(owner, path)
    due(application)
    if stop == "disabled":
        with application.app_context():
            User.query.one().disabled_at = datetime.now(UTC)
            db.session.commit()
    elif stop == "pause":
        with application.app_context():
            db.session.add(AutomationSettings(organization_id=1, paused=True))
            db.session.commit()
    elif stop == "archive":
        assert owner.post(path + "/archive", json={"version": row["version"]}).status_code == 200
    elif stop == "disconnect":
        result = owner.post(f"{SETTINGS}?workspace=1", data={"action": "disconnect", "version": 1})
        assert result.status_code == 303
    elif stop == "manual":
        result = owner.post(path + "/followup", json={"days": 0, "version": row["version"]})
        assert result.json == {"next_date": None}
    else:
        smtp.reject = True
    assert run(application) == run(application) == 0
    assert len(smtp.messages) == int(stop == "failure")
    with application.app_context():
        assert InvoiceReminder.query.count() == int(stop == "failure")
        assert bool(FollowUp.query.one().next_date) == (stop == "pause")


def test_company_mailbox_mobile_browser(browser_owner, live_url, smtp):
    page = browser_owner
    page.set_viewport_size({"width": 375, "height": 820})
    page.goto(live_url + SETTINGS)
    page.get_by_label("Email address").fill(ADDRESS)
    page.get_by_label("Outgoing server").fill(HOST)
    page.get_by_label("App password").fill(PASSWORD)
    page.get_by_role("button", name="Verify and connect").click()
    expect(page.get_by_role("heading", name=ADDRESS)).to_be_visible()
    assert not smtp.messages
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.goto(live_url + "/invoices/7")
    page.get_by_role("button", name="Send email", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("To", exact=True)).to_have_value("marco@alpinelabs.test")
    dialog.get_by_label("Subject").fill("Your project invoice")
    dialog.get_by_role("button", name="Send now").click()
    expect(page.get_by_role("heading", name="Email history")).to_be_visible()
    expect(page.get_by_text("Email sent", exact=True).first).to_be_visible()
    assert len(smtp.messages) == 1 and smtp.messages[0]["Subject"] == "Your project invoice"
    page.get_by_text("Automatic reminders", exact=True).click()
    page.get_by_label("Days after each deadline").fill("4")
    page.get_by_role("button", name="Schedule by email").click()
    expect(page.get_by_role("button", name="Stop reminders")).to_be_visible()
    page.get_by_role("button", name="Stop reminders").click()
    expect(page.get_by_text("Automatic reminders", exact=True)).to_be_visible()
    assert len(smtp.messages) == 1


def test_emailed_quote_can_be_reviewed_and_signed_without_an_account(application, smtp):
    owner = register(application)
    assert connect(owner).status_code == 303
    quote = draft(owner, kind="quote")
    path = f"/api/invoices/{quote['id']}"
    draft_response = owner.put(path, json={
        "version": quote["version"], "language": "de",
        "customer": {"name": "Muster AG", "email": "muster@example.test"},
        "items": [{"name": "Montage", "price": "150"}],
    })
    assert draft_response.status_code == 200
    doc = owner.post(path + "/issue", json={"version": draft_response.json["version"]}).json
    payload = {"version": doc["version"], "request_id": "quote-sent-100"}
    for key in ("additional_to", "cc", "bcc"):
        blocked = owner.post(path + "/delivery", json={**payload, key: ["other@example.test"]})
        assert blocked.status_code == 422 and not smtp.messages
    result = owner.post(path + "/delivery", json=payload)
    assert result.json["status"] == "accepted"
    message, = smtp.messages
    token = re.search(r"/shared/quote#([\w-]{43})", message.get_body().get_content())[1]
    guest = application.test_client()
    public = "/shared/quote"
    page = guest.post(public, data={"token": token})
    assert "Unterschreiben und annehmen" in page.text
    attached_pdf = next(message.iter_attachments()).get_payload(decode=True)
    assert guest.post(public + "/pdf", data={"token": token}).data == attached_pdf
    signature = {"token": token, "name": "Max Muster", "email": "muster@example.test", "agree": "yes",
                 "digest": sha256(attached_pdf).hexdigest()}
    assert guest.post(public + "/sign", data=signature).status_code == 200
    saved = owner.get(path).json
    assert saved["quote_signature"]["name"] == signature["name"]
    assert saved["delivery_status"] == "viewed" and saved["quote_decision"] == "accepted"
    assert owner.get(path + "/signed-quote.pdf?original=1").data == attached_pdf
    assert len(smtp.messages) == 1


@pytest.mark.parametrize("generated", [False, True])
def test_private_payslip_delivery(application, smtp, generated):
    from test_payroll import confirm, employee, review

    from app.payroll import PayslipDelivery

    owner = register(application)
    assert connect(owner).status_code == 303
    person = employee(owner)
    if generated:
        result = owner.post("/api/payroll/generate", json={
            "employee_id": person["id"], "start": "2026-08-01", "end": "2026-08-31",
        })
        path = "/api/payroll/generated/" + result.headers["X-Payslip-ID"]
    else:
        detail, _ = review(owner, person["id"])
        slip, = confirm(owner, detail)
        path = f"/api/payroll/{slip['id']}"
    route = path + "/delivery"
    recipient = person["email"]
    assert owner.get(route).json == {"sender": ADDRESS, "recipient": recipient, "last_id": 0, "history": []}
    data = {"confirm": recipient, "request_id": "direct-payroll-0001", "last_id": 0}
    other = register(application, "other@example.test")
    assert other.post(route, json=data).status_code == 404
    for patch in ({"confirm": "other@example.test"}, {"recipient": "other@example.test"}, {"confirm": True}):
        assert owner.post(route, json={**data, **patch}).status_code == 422
    assert owner.post(route, json={**data, "expected_sender": "removed@example.test"}).status_code == 409
    assert not smtp.messages
    receipt = owner.post(route, json=data)
    assert receipt.json["status"] == "accepted"
    assert owner.post(route, json=data).json == receipt.json
    assert owner.post(route, json={**data, "request_id": "direct-payroll-0002"}).status_code == 409
    message, = smtp.messages
    assert str(message["From"]) == ADDRESS and str(message["To"]) == recipient
    assert "Lohnabrechnung" in message["Subject"]
    assert ("2026-08-01 – 2026-08-31" if generated else "2026-01") in message["Subject"]
    assert "/shared/" not in message.get_body().get_content()
    pdf, = message.iter_attachments()
    assert pdf.get_payload(decode=True).startswith(b"%PDF")
    history = owner.get(route).json
    assert history["last_id"] == receipt.json["id"] and history["history"][0]["status"] == "accepted"
    if generated:
        result = owner.put("/api/payroll/employees/" + str(person["id"]),
                           json={"version": person["version"], "email": "other@example.test"})
    else:
        result = owner.post(path + "/void", json={"reason": "Corrected salary"})
    assert result.status_code == 200
    assert owner.post(route, json={**data, "last_id": history["last_id"]}).status_code == 409
    with application.app_context():
        assert PayslipDelivery.query.count() == 1 and not PublicLink.query.count()
        member = db.session.get(Membership, (1, 1))
        member.role, member.permissions = "editor", ["payroll"]
        Mailbox.query.one().allow_staff = True
        db.session.commit()
    assert owner.get(route).status_code == owner.post(route, json=data).status_code == 403
    assert len(smtp.messages) == 1


def test_payslip_confidential_confirmation_in_browser(browser_owner, live_url, smtp):
    from test_payroll_ui import employee, fits_screen

    page = browser_owner
    page.set_default_timeout(12000)
    page.goto(live_url + SETTINGS)
    page.get_by_label("Email address").fill(ADDRESS)
    page.get_by_label("Outgoing server").fill(HOST)
    page.get_by_label("App password").fill(PASSWORD)
    page.get_by_role("button", name="Verify and connect").click()
    expect(page.get_by_role("heading", name=ADDRESS)).to_be_visible()
    page.goto(live_url + "/payroll")
    employee(page, "Alex Test")
    page.set_viewport_size({"width": 375, "height": 820})
    page.get_by_role("button", name="Share", exact=True).click()
    dialog = page.get_by_role("dialog")
    send = dialog.get_by_role("button", name="Send payslip")
    expect(send).to_be_disabled()
    expect(dialog).to_contain_text("employee@example.org")
    fits_screen(page)
    assert not smtp.messages
    dialog.get_by_role("checkbox").check()
    send.click()
    expect(dialog.get_by_role("status")).to_contain_text("Accepted by mail server")
    assert len(smtp.messages) == 1
    dialog.get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Share", exact=True).click()
    expect(dialog.get_by_role("button", name="Send again")).to_be_disabled()
    dialog.get_by_text("Email history").click()
    expect(dialog.locator("details[open]")).to_contain_text("Accepted by mail server")
    assert len(smtp.messages) == 1


def test_payslip_workspace_key_handles_uncertain_result_without_retry(application, smtp):
    from test_payroll import employee
    from test_workspace_api import PREFIX, permit

    owner = register(application)
    assert connect(owner).status_code == 303
    person = employee(owner)
    row = owner.post("/api/payroll/generate", json={
        "employee_id": person["id"], "start": "2026-09-01", "end": "2026-09-25",
    })
    url = PREFIX + "/payroll/generated/" + row.headers["X-Payslip-ID"] + "/delivery"
    headers, _ = permit(owner)
    headers.pop("Idempotency-Key", None)
    agent = application.test_client()
    state = agent.get(url, headers=headers)
    assert state.status_code == 200
    data = {"confirm": state.json["recipient"], "last_id": state.json["last_id"]}
    assert agent.post(url, json=data, headers=headers).status_code == 422
    headers["Idempotency-Key"] = "salary-submit-553"
    smtp.drop = True
    for _ in range(2):
        result = agent.post(url, json=data, headers=headers)
        assert result.status_code == 200 and result.json["status"] == "unknown"
    assert len(smtp.messages) == 1
    assert agent.get(url, headers=headers).json["history"][0]["status"] == "unknown"
