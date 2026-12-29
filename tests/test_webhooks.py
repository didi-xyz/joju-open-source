"""Exercise business transactions and a loopback-only HTTPS receiver."""
import base64
import hmac
import json
import re
import socket
import ssl
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from joju_mailbox import confirm_in_browser
from playwright.sync_api import expect
from test_backend import app, issue, register  # noqa: F401
from test_company_delivery import HOST, certificate, oid
from test_expenses import post
from test_integrations import BODY, INVOICES, KEYS, headers, new_key
from test_payment_corrections import correction
from test_portability import archive
from test_public_demo import demo_app, start  # noqa: F401
from test_quote_acceptance import link, signature
from test_quote_workflow import issue_quote
from test_reconciliation import SAMPLE, company, invoice, upload  # noqa: F401

from app import webhook_transport as transport
from app.automations import AutomationSettings
from app.extensions import db
from app.integrations import ApiKey
from app.models import AuditEvent, Membership, User, utcnow
from app.partner_oauth import Client, _challenge
from app.webhook_dispatch import _claim, _send, dispatch, purge
from app.webhook_events import EVENTS, Attempt, Endpoint

PATH = "/settings/webhooks"
URL = "https://hooks.example.test/secret-path?token=private"


@pytest.fixture
def inbox(monkeypatch):
    sent = []

    def deliver(url, secret, event_id, data):
        assert url == URL
        assert not db.session().in_transaction()
        body = json.loads(data)
        assert body["id"] == event_id and set(body) == {"id", "type", "timestamp", "workspace_id", "data"}
        assert set(body["data"]) <= {"id", "invoice_id", "reverses_id"}
        sent.append((secret, data))
        return 202

    monkeypatch.setattr(transport, "destination", lambda h: "8.8.8.8")
    monkeypatch.setattr(transport, "post", deliver)
    return sent


def change(client, action, **fields):
    return client.post(f"{PATH}?workspace={oid(client)}", data={"action": action, **fields})


def connect(app, owner, selected=EVENTS, activate=True):
    result = change(owner, "create", url=URL, event=list(selected))
    assert result.status_code == 200 and "no-store" in result.headers["Cache-Control"]
    secret = re.search(r"whsec_[a-zA-Z0-9+/]+=*", result.text)[0]
    company = oid(owner)
    with app.app_context():
        hook = Endpoint.query.filter_by(organization_id=company).one()
        assert secret not in hook.credential and URL not in hook.credential and not hook.active
        args = {"endpoint": hook.id, "version": hook.version}
    assert URL not in result.text
    assert secret not in owner.get(PATH).text
    if activate:
        assert change(owner, "test", **args).status_code == 303
        with app.app_context():
            assert dispatch() == 1
            hook = db.session.get(Endpoint, args["endpoint"])
            assert hook.active
            args["version"] = hook.version
    return secret, args


def test_all_document_paths_share_transactional_events(app, inbox):
    owner = register(app)
    secret, _ = connect(app, owner)
    url, doc = issue(owner)
    assert owner.post(url + "/mark-sent", json={"version": doc["version"]}).status_code == 200
    assert owner.post(url + "/reminders", json={"level": 1, "version": owner.get(url).json["version"]}).status_code == 201
    assert owner.post(url + "/payments", json={"amount": "8.10"}).status_code == 200
    assert owner.post(url + "/payments", json={"amount": "101"}).status_code == 422
    paid = owner.post(url + "/payments", json={"amount": "100"}).json
    path, data = correction(url, paid)
    assert owner.post(path, json=data).status_code == 200
    assert len(inbox) == 1
    with app.app_context():
        assert dispatch() == 10
        assert dispatch() == 0
    assert {key for key, _ in inbox} == {secret}
    events = [json.loads(raw) for _, raw in inbox]
    assert [r["type"] for r in events] == [
        "webhook.test", "customer.created", "product.created", "invoice.created", "invoice.issued", "invoice.sent",
        "invoice.reminder_created", "payment.recorded", "payment.recorded", "invoice.paid", "payment.reversed",
    ]
    assert events[-1]["data"]["reverses_id"] == events[7]["data"]["id"]
    assert events[9]["data"] == {"id": doc["id"]}
    assert len({r["id"] for r in events}) == len(events)
    assert all(r["workspace_id"] == oid(owner) for r in events)


def test_api_idempotency_and_invalid_requests_do_not_duplicate_events(app, inbox):
    owner = register(app)
    connect(app, owner)
    client = app.test_client()
    secret, _ = new_key(owner, can_issue=True)
    auth = headers(secret)
    request = {**BODY, "issue": True}
    assert client.post(INVOICES, json={**request, "discount_type": "fixed", "discount": "241"},
                       headers=auth).status_code == 422
    created = client.post(INVOICES, headers=auth, json=request)
    assert created.status_code == 201
    assert client.post(INVOICES, headers=auth, json=request).status_code == 200
    with app.app_context():
        assert dispatch() == 2
    assert [json.loads(body)["type"] for _, body in inbox[1:]] == ["invoice.created", "invoice.issued"]
    assert all(json.loads(body)["data"] == {"id": created.json["id"]} for _, body in inbox[1:])


def test_bank_import_is_silent_until_confirmed_and_replay_is_safe(app, company, inbox):
    connect(app, company, ["payment.recorded", "invoice.paid"])
    doc = invoice(company)
    preview = upload(company, SAMPLE)
    with app.app_context():
        assert dispatch() == 0
    upload(company, SAMPLE, preview["token"])
    upload(company, SAMPLE, preview["token"], expected=200)
    with app.app_context():
        assert dispatch() == 2
    assert [json.loads(body)["type"] for _, body in inbox[1:]] == ["payment.recorded", "invoice.paid"]
    assert json.loads(inbox[1][1])["data"]["invoice_id"] == doc["id"]


def test_quote_expense_events_signature_and_cross_workspace(app, inbox):
    owner = register(app)
    other = register(app, "other@work.test")
    secret, settings = connect(app, owner)
    assert change(other, "delete", **settings).status_code == 404
    assert owner.post(f"{PATH}?workspace={oid(other)}", data={"action": "delete", **settings}).status_code == 409
    assert owner.post(PATH, data={"action": "delete", **settings}).status_code == 409
    assert "hooks.example.test" not in other.get(PATH).text
    issue(other)
    post(other)
    path, _ = issue_quote(owner)
    visitor = app.test_client()
    token = link(owner, path)
    action = visitor.post("/shared/quote/sign", data=signature(visitor, token))
    assert action.status_code == 200
    expense = post(owner, frequency="once")
    path = f'/api/expenses/{expense["id"]}'
    changed = owner.put(path, json={**expense, "amount": "200"})
    assert changed.status_code == 200, changed.json
    assert owner.delete(path, json=changed.json).status_code == 200
    with app.app_context():
        assert dispatch() == 6
    assert [json.loads(raw)["type"] for _, raw in inbox[1:]] == [
        "quote.created", "quote.issued", "quote.accepted", "expense.created", "expense.updated", "expense.stopped",
    ]
    assert all(key == secret for key, _ in inbox)
    listing = owner.get(PATH)
    assert "quote.accepted" in listing.text and "HTTP 202" in listing.text
    assert URL not in listing.text and secret not in listing.text


def test_activation_rotation_revoke_and_selected_events(app, inbox):
    owner = register(app)
    secret, args = connect(app, owner, ["invoice.issued"], activate=False)
    bundle, _ = archive(owner)
    with bundle:
        data = b"\n".join(bundle.read(name) for name in bundle.namelist())
    assert b"hooks.example.test" in data and b"secret-path" not in data and secret.encode() not in data
    issue(owner)
    assert change(owner, "create", url=URL, event="invoice.created").status_code == 422
    assert change(owner, "create", url=URL, event="payroll.sensitive").status_code == 422
    assert not inbox
    assert change(owner, "test", **args).status_code == 303
    assert change(owner, "test", **args).status_code == 422
    with app.app_context():
        assert dispatch() == 1
        assert dispatch() == 0
    assert change(owner, "delete", **args).status_code == 409
    args["version"] += 1
    issue(owner)
    rotated = change(owner, "rotate", **args)
    assert rotated.status_code == 200 and secret not in rotated.text
    second = re.search(r"whsec_[a-zA-Z0-9+/]+=*", rotated.text)[0]
    args["version"] += 1
    with app.app_context():
        assert dispatch() == 0
    assert change(owner, "test", **args).status_code == 303
    with app.app_context():
        assert dispatch() == 2
    assert inbox[-1][0] == inbox[-2][0] == second
    assert json.loads(inbox[-1][1])["type"] == "invoice.issued"
    args["version"] += 1
    issue(owner)
    assert change(owner, "events", event="expense.created", **args).status_code == 303
    with app.app_context():
        assert dispatch() == 0
    post(owner)
    args["version"] += 1
    assert change(owner, "delete", **args).status_code == 303
    with app.app_context():
        assert dispatch() == 0 and not Endpoint.query.count() and not Attempt.query.count()


def test_pause_expiry_and_demoted_owner(app, inbox):
    owner = register(app)
    connect(app, owner)
    company = oid(owner)
    with app.app_context():
        db.session.add(AutomationSettings(organization_id=company, paused=True))
        db.session.commit()
    issue(owner)
    with app.app_context():
        assert dispatch() == 0
        AutomationSettings.query.update(dict(paused=False))
        User.query.update(dict(disabled_at=utcnow()))
        db.session.commit()
        assert dispatch() == 0
        User.query.update(dict(disabled_at=None))
        Membership.query.update(dict(role="editor"))
        db.session.commit()
        assert dispatch() == 0
        Attempt.query.update(dict(created_at=utcnow() - timedelta(days=31)))
        purge()
        db.session.commit()
        assert not Attempt.query.count()
    assert owner.get(PATH).status_code == 403
    assert change(owner, "create", url=URL, event="payment.recorded").status_code == 403
    assert len(inbox) == 1


def _partner_connection(app, owner):
    from test_partner_oauth import URI, VERIFY, bearer, tokens

    developer = register(app, "developer@example.test")
    settings = f"/settings/developers?workspace={oid(developer)}"
    page = developer.post(settings, data=dict(name="Partner", redirect_uri=URI))
    secret = re.search('id="new-secret" readonly value="([^"]+)"', page.text)[1]
    with app.app_context():
        app_id, identifier = Client.query.with_entities(Client.id, Client.identifier).one()
    path = "/api/oauth/authorize"
    consent = owner.get(path, query_string=dict(
        client_id=identifier, redirect_uri=URI, scope="post_webhooks", response_type="code",
        state="webhook-test", code_challenge=_challenge(VERIFY), code_challenge_method="S256"))
    proof = re.search('name="proof" value="([^"]+)"', consent.text)[1]
    callback = owner.post(f"{path}?workspace={oid(owner)}", data=dict(proof=proof, decision="allow"))
    code = parse_qs(urlsplit(callback.location).query)["code"][0]
    auth = (identifier, secret)
    token = tokens(app.test_client(), auth, code)
    return bearer(token), developer, settings, app_id, auth, token


@pytest.mark.parametrize("reason", ["revoke-key", "expire-key", "revoke-grant", "revoke-app", "delete-app"])
def test_connection_loss_blocks_new_queued_and_claimed_events(app, inbox, reason):
    from test_workspace_api import PREFIX, permit

    owner = register(app)
    client = app.test_client()
    if reason.endswith("-key"):
        headers, key_id = permit(owner)
    else:
        headers, developer, settings, app_id, auth, token = _partner_connection(app, owner)
        with app.app_context():
            key_id = ApiKey.query.one().id
    created = client.post(PREFIX + "/webhooks", headers=headers, json=dict(url=URL, events=["customer.created"]))
    assert created.status_code == 201, created.text
    hook = created.json
    assert change(owner, "test", endpoint=hook["id"], version=hook["version"]).status_code == 303
    with app.app_context():
        assert Endpoint.query.one().api_key_id == key_id
        assert dispatch() == 1
    for name in ("Claimed", "Queued"):
        assert owner.post("/api/customers", json=dict(name=name)).status_code == 201
    with app.app_context():
        claim = _claim()
        assert claim and Attempt.query.filter_by(status="pending").count() == 1

    if reason == "revoke-key":
        assert owner.delete(f"{KEYS}/{key_id}").status_code == 200
    elif reason == "expire-key":
        with app.app_context():
            db.session.get(ApiKey, key_id).expires_at = utcnow() - timedelta(seconds=1)
            db.session.commit()
    elif reason == "revoke-grant":
        assert client.post("/api/oauth/revoke", auth=auth, data={"token": token["refresh_token"]}).status_code == 200
    elif reason == "revoke-app":
        assert developer.post(settings, data=dict(revoke=app_id)).status_code == 303
    else:
        with app.app_context():
            db.session.delete(db.session.get(Client, app_id))
            db.session.commit()

    assert owner.post("/api/customers", json=dict(name="After revocation")).status_code == 201
    with app.app_context():
        assert Attempt.query.filter_by(event_type="customer.created").count() == 2
        _send(*claim)
        assert dispatch() == 0
        version = Endpoint.query.one().version
    assert len(inbox) == 1
    assert change(owner, "test", endpoint=hook["id"], version=version).status_code == 409
    assert change(owner, "delete", endpoint=hook["id"], version=version).status_code == 303


def test_attempts_backoff_and_retry(app, inbox, monkeypatch):
    owner = register(app)
    _, args = connect(app, owner, ["expense.created"])
    post(owner)
    captured = []
    deliver = transport.post

    def unavailable(url, secret, event_id, payload):
        captured.append(payload)
        if len(captured) == 1:
            raise OSError("Never log " + url)
        return 307

    monkeypatch.setattr(transport, "post", unavailable)
    with app.app_context():
        for i in range(6):
            assert dispatch() == 1 and dispatch() == 0
            item = Attempt.query.filter_by(event_type="expense.created").one()
            assert item.attempts == i + 1
            if i < 5:
                assert item.status == "pending" and item.next_at
                item.next_at = utcnow() - timedelta(minutes=1)
                db.session.commit()
        assert item.status == "failed" and item.next_at is None
        retry_id = item.id
    assert len(captured) == 6 and len(set(captured)) == 1
    assert change(owner, "retry", attempt=retry_id, **args).status_code == 303
    monkeypatch.setattr(transport, "post", deliver)
    with app.app_context():
        assert dispatch() == 1 and inbox[-1][1] == captured[0]
    assert change(owner, "retry", attempt=retry_id, **args).status_code == 404


def test_outbox_matches_rollback_and_recovers_expired_lease(app, inbox):
    owner = register(app)
    connect(app, owner)
    company = oid(owner)
    with app.app_context():
        db.session.add(AuditEvent(organization_id=company, action="expense_added", details={"expense": 42}))
        db.session.flush()
        assert Attempt.query.filter_by(event_type="expense.created").count() == 1
        db.session.rollback()
        assert not Attempt.query.filter_by(event_type="expense.created").count()
    post(owner)
    with app.app_context():
        first = _claim()
        assert first and _claim() is None
        Attempt.query.filter_by(id=first[0]).update(dict(next_at=utcnow() - timedelta(seconds=1)))
        db.session.commit()
        retry = _claim()
        assert retry[0] == first[0] and retry[1] != first[1]
        _send(*first)
        assert len(inbox) == 1
        _send(*retry)
        assert len(inbox) == 2
        assert dispatch() == 0


def test_sandbox_and_demo_cannot_subscribe(app, demo_app, inbox):
    demo = start(demo_app)
    assert demo.get(PATH).status_code in {302, 403, 404}
    owner = register(app)
    connect(app, owner)
    issue(owner)
    app.config["SANDBOX"] = True
    assert owner.get(PATH).status_code == 403
    with app.app_context():
        assert dispatch() == 0
    assert len(inbox) == 1


def test_sign_standard_webhooks_raw_utf8_request():
    body = '{"currency":"CHF","name":"Zürich"}'.encode()
    key = bytes(range(32))
    secret = "whsec_" + base64.b64encode(key).decode()
    expected = hmac.digest(key, b"evt_123.1730000000." + body, "sha256")
    result = transport.sign_headers(secret, "evt_123", body, 1730000000)
    assert result == {"webhook-id": "evt_123", "webhook-timestamp": "1730000000",
                      "webhook-signature": "v1," + base64.b64encode(expected).decode()}


def test_outbound_validation_and_rebinding(monkeypatch):
    monkeypatch.setattr(transport._Connection, "connect", lambda self: pytest.fail("Unexpected network"))
    addresses = ["8.8.8.8"]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(None, None, None, None, (v, 0)) for v in addresses])
    monkeypatch.setattr(transport, "public_origin", lambda: "https://billing.example.org:8443")
    for url in ("http://a.example", "https://127.0.0.1", "https://[::1]",
                "https://billing.example.org", "https://hooks.billing.example.org",
                "https://a.example:8000/", "https://a.example/#credentials", "https://user:token@a.example",
                "https://a.example/\r\nHeader", "https://a.example\\@b.example"):
        with pytest.raises(ValueError):
            transport.target(url)
    assert transport.target(URL) == ("hooks.example.test", "/secret-path?token=private", "8.8.8.8")
    for ip in ("10.0.0.1", "127.0.0.1", "169.254.169.254", "168.63.129.16", "100.64.0.1", "224.0.0.2"):
        addresses[:] = ["8.8.8.8", ip]
        with pytest.raises(ValueError):
            transport.post(URL, transport.new_secret(), "evt_test", b"{}")


def test_pinned_https_post_signs_real_bytes_and_never_follows_redirects(tmp_path, monkeypatch):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(307)
            self.send_header("Location", "https://other.example.test/")
            self.end_headers()

        def log_message(self, *args):
            pass

    tls, chain = certificate(tmp_path)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        pinned = []

        class LocalSocket(socket.socket):
            def connect(self, address):
                assert address == ("8.8.8.8", 443)
                return super().connect(server.server_address)

        monkeypatch.setattr(transport, "socket", SimpleNamespace(
            AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM, SHUT_RDWR=socket.SHUT_RDWR, socket=LocalSocket))
        monkeypatch.setattr(transport, "ssl", SimpleNamespace(
            create_default_context=lambda: ssl.create_default_context(cafile=chain), TLSVersion=ssl.TLSVersion))
        monkeypatch.setattr(transport, "destination", lambda host: pinned.append(host) or "8.8.8.8")
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.04}, daemon=True)
        worker.start()
        try:
            body = '{"name":"Genève"}'.encode()
            secret = transport.new_secret()
            assert transport.post(f"https://{HOST}/events?a=1", secret, "evt_test", body) == 307
            assert pinned == [HOST]
            (path, headers, sent), = received
            assert path == "/events?a=1" and headers["Host"] == HOST and sent == body
            assert "Cookie" not in headers and "Authorization" not in headers
            expected = transport.sign_headers(secret, "evt_test", body, int(headers["webhook-timestamp"]))
            assert all(headers[k] == v for k, v in expected.items())
            with pytest.raises(ssl.SSLCertVerificationError):
                transport.post(URL, secret, "evt_test", body)
            assert len(received) == 1
        finally:
            server.shutdown()
            worker.join()


def test_settings_browser_mobile_and_csrf(live_url, page, inbox):
    page.set_default_timeout(7000)
    page.set_viewport_size({"width": 320, "height": 850})
    page.goto(live_url + "/register?lang=en")
    page.locator("[name=name]").fill("Alex")
    page.locator("[name=company]").fill("Studio")
    page.locator("[name=email]").fill("alex@example.test")
    page.locator("[name=password]").fill("local-test-pass")
    page.locator("[name=accept_terms]").check()
    page.locator("form .primary").click()
    confirm_in_browser(page)
    page.wait_for_url(re.compile(r".*/(invoices|dashboard|settings).*"))
    page.goto(live_url + PATH)
    expect(page.locator(".wh-settings")).to_be_visible()
    assert page.request.post(live_url + PATH, form={"action":"create", "url": URL}).status == 400
    page.get_by_label("Destination URL").fill(URL)
    payments = page.locator(".wh-group").filter(has_text="Payments")
    payments.locator("summary").click()
    payments.get_by_role("button", name="Select all").click()
    expect(payments.locator("summary")).to_contain_text("2 / 2")
    payments.get_by_role("button", name="Clear").click()
    page.get_by_label("payment.recorded").check()
    expect(payments.locator("summary")).to_contain_text("1 / 2")
    page.get_by_role("button", name="Create webhook").click()
    expect(page.locator("#webhook-secret")).to_be_visible()
    page.evaluate("Object.defineProperty(navigator,'clipboard',{value:{writeText: t => { window.saved = t }}})")
    page.get_by_role("button", name="Copy secret").click()
    expect(page.get_by_text("Copied", exact=True)).to_be_visible()
    assert page.evaluate("window.saved") == page.locator("#webhook-secret").text_content()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#webhook-secret")).to_have_count(0)
    expect(page.get_by_text("webhook.test", exact=True)).to_be_visible()
    assert not inbox
