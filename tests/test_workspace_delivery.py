"""One-call issuance, SMTP, recovery and webhook control with only local transports."""
from concurrent.futures import ThreadPoolExecutor
import json
import re

import pytest
from test_api_permissions import custom
from test_api_sandbox import ROOT, WORK, begin
from test_backend import app, register  # noqa: F401
from test_company_delivery import ADDRESS, connect, smtp  # noqa: F401
from test_webhooks import URL, connect as subscribe, inbox  # noqa: F401
from test_workspace_api import PREFIX, permit

from app import company_smtp
from app.delivery import Delivery
from app.models import Invoice, PublicLink
from app.webhook_dispatch import dispatch
from app.webhook_events import Attempt, Endpoint

SEND = PREFIX + "/invoices/send"
HOOKS = PREFIX + "/webhooks"
PAYLOAD = {"customer": {"name": "Customer", "email": "buyer@example.test"},
           "items": [{"name": "Consulting", "price": "120.00"}]}


def test_combined_send_catalog_override_and_private_copies(app, smtp):
    owner = register(app)
    assert connect(owner).status_code == 303
    customer = owner.post("/api/customers", json={"name": "Buyer", "email": "buyer@example.test", "terms": 7}).json
    product = owner.post("/api/products", json={"name": "Editing", "price": "80.00", "tax": "0"}).json
    auth, _ = custom(owner, "post_invoices_send")
    data = dict(customer_id=customer["id"], items=[
        {"product_id": product["id"], "quantity": "2"},
        {"product_id": product["id"], "price": "30"},
        {"name": "Travel", "price": "10", "quantity": "1"}],
        sender=ADDRESS, subject="Your invoice", body="The PDF is attached.", recipient="pay@example.test",
        additional_to=["orders@example.test"], cc=["office@example.test"], bcc=["private@example.test"], link=True)
    client = app.test_client()
    result = client.post(SEND, json=data, headers=auth)
    assert result.status_code == 201, result.text
    row = result.json
    assert row["delivery"]["status"] == "accepted"
    assert row["delivery"]["bcc"] == data["bcc"]
    assert client.get(row["pdf_url"], headers=auth).status_code == 403
    assert client.get(PREFIX + "/customers", headers=auth).status_code == 403
    url = "/api/invoices/" + str(row["invoice_id"])
    doc = owner.get(url).json
    assert doc["state"] == "issued" and doc["number"] == row["number"] and doc["version"] == row["version"]
    assert doc["customer"]["email"] == "buyer@example.test" and doc["terms"] == 7
    assert doc["items"][0]["product_id"] == product["id"] and doc["totals"]["total"] == "200.00"
    retry = client.post(SEND, json=data, headers=auth)
    assert retry.status_code == 200 and retry.json == row and retry.headers["Idempotency-Replayed"] == "true"
    assert client.post(SEND, json={**data, "bcc": []}, headers=auth).status_code == 409
    other, _ = custom(owner, "post_invoices")
    assert client.post(SEND, json=data, headers=other).status_code == 403
    assert owner.post("/api/invoices/send", json=data).status_code == 404
    message, = smtp.messages
    assert str(message["To"]) == data["recipient"] + ", orders@example.test"
    assert row["delivery"]["additional_to"] == data["additional_to"]
    assert str(message["Cc"]) == data["cc"][0]
    assert b"private@example.test" not in message.as_bytes() and message["Bcc"] is None
    assert any("private@example.test" in line for line in smtp.envelopes)
    assert str(message["Subject"]) == data["subject"] and "/shared/" in message.get_body().get_content()
    assert next(message.iter_attachments()).get_payload(decode=True).startswith(b"%PDF")


def test_combined_validation_rolls_back_number_and_no_cross_workspace_access(app, smtp):
    owner = register(app)
    other = register(app, "other@example.test")
    auth, _ = permit(owner)
    customer = other.post("/api/customers", json={"name": "Another company"}).json
    product = other.post("/api/products", json={"name": "Service", "price": "20"}).json
    client = app.test_client()
    assert client.post(SEND, headers=auth, json=PAYLOAD).status_code == 409
    assert connect(owner).status_code == 303
    assert client.post(SEND, headers={"Authorization": auth["Authorization"]}, json=PAYLOAD).status_code == 422
    assert client.post(SEND, headers=auth, json={"customer_id": customer["id"], "items": PAYLOAD["items"]}).status_code == 404
    assert client.post(SEND, headers=auth, json={**PAYLOAD, "items": [{"product_id": product["id"]}]}).status_code == 404
    for fields in [{"sender": "other@example.test"}, {"cc": ["buyer@example.test"]}, {"bcc": ["a\r\n@example.test"]},
                   {"cc": ["copy@example.test"], "bcc": ["COPY@example.test"]}, {"cc": "copy@example.test"},
                   {"cc": ["copy@example.test"] * 11}, {"items": []}, {"customer_id": customer["id"]},
                   {"customer": {"name": "No address"}}, {"link": "true"}, {"business": {"name": "Other"}}]:
        result = client.post(SEND, headers=auth, json={**PAYLOAD, **fields})
        assert result.status_code == 422, (fields, result.text)
    with app.app_context():
        assert Invoice.query.count() == Delivery.query.count() == PublicLink.query.count() == 0
    assert not smtp.messages
    result = client.post(SEND, headers=auth, json=PAYLOAD)
    assert result.json["number"] == "0001"


@pytest.mark.parametrize("policy,expected", [("drop", "unknown"), ("reject", "failed")])
def test_combined_recovers_after_smtp_failure_without_duplicate_invoice(app, smtp, inbox, policy, expected):
    owner = register(app)
    auth, _ = permit(owner)
    assert connect(owner).status_code == 303
    subscribe(app, owner)
    setattr(smtp, policy, True)
    client = app.test_client()
    data = dict(PAYLOAD, link=True)
    result = client.post(SEND, json=data, headers=auth)
    assert result.status_code == 201 and result.json["delivery"]["status"] == expected, result.text
    setattr(smtp, policy, False)
    assert client.post(SEND, json=data, headers=auth).json == result.json
    assert len(smtp.messages) == 1
    row = result.json
    with app.app_context():
        assert Invoice.query.one().delivery_status == "unsent"
        assert PublicLink.query.one().revoked is (policy == "reject")
        assert Attempt.query.filter_by(event_type="email." + expected).count() == 1
    if expected == "failed":
        retry = client.post(PREFIX + f"/invoices/{row['invoice_id']}/delivery",
                            headers={**auth, "Idempotency-Key": "send-again-after-fix"},
                            json={"version": row["version"], "last_delivery_id": row["delivery"]["id"], "link": False})
        assert retry.status_code == 200 and retry.json["status"] == "accepted", retry.text
        with app.app_context():
            assert Invoice.query.one().delivery_status == "sent" and Delivery.query.count() == 2


def test_same_combined_request_racing_has_one_claim(app, smtp):
    owner = register(app)
    assert connect(owner).status_code == 303
    auth, _ = permit(owner)

    def run(_):
        return app.test_client().post(SEND, headers=auth, json=PAYLOAD)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, range(2)))
    assert sorted(row.status_code for row in results) == [200, 201], [row.text for row in results]
    assert len({row.json["invoice_id"] for row in results}) == 1
    assert len({row.json["delivery"]["id"] for row in results}) == 1
    with app.app_context():
        assert len(smtp.messages) == Invoice.query.count() == Delivery.query.count() == 1


def test_crash_after_durable_claim_returns_unknown_and_never_reissues(app, smtp, monkeypatch):
    from app import delivery

    owner = register(app)
    assert connect(owner).status_code == 303
    auth, _ = permit(owner)
    client = app.test_client()

    def interrupted(*_):
        raise RuntimeError("Interrupted during SMTP submission")

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "_submit", interrupted)
        with pytest.raises(RuntimeError, match="Interrupted"):
            client.post(SEND, headers=auth, json=PAYLOAD)
    found = client.post(SEND, headers=auth, json=PAYLOAD)
    assert found.status_code == 200 and found.json["delivery"]["status"] == "unknown"
    with app.app_context():
        assert Invoice.query.count() == Delivery.query.count() == 1
    assert not smtp.messages


def test_copy_acceptance_does_not_mark_invoice_sent_if_main_recipient_refused(app, smtp):
    owner = register(app)
    auth, _ = permit(owner)
    assert connect(owner).status_code == 303
    smtp.refused = b"buyer@example.test"
    client = app.test_client()
    sent = client.post(SEND, headers=auth, json=dict(PAYLOAD, bcc=["archive@example.test"]))
    assert sent.json["delivery"]["status"] == "partial"
    assert sent.json["delivery"]["failures"] == {"buyer@example.test": "550"}
    with app.app_context():
        assert Invoice.query.one().delivery_status == "unsent"
    assert len(smtp.messages) == 1


def test_mailbox_dsn_matches_exact_delivery_and_recipient_and_deduplicates(app, smtp, inbox):
    owner = register(app)
    auth, _ = permit(owner)
    assert connect(owner).status_code == 303
    subscribe(app, owner)
    smtp.dsn, smtp.refused = True, b"refused@example.test"
    client = app.test_client()
    result = client.post(SEND, headers=auth, json=dict(PAYLOAD, cc=["refused@example.test"]))
    assert result.status_code == 201, result.text
    item = result.json["delivery"]
    assert item["status"] == "partial" and item["failures"] == {"refused@example.test": "550"}
    assert item["dsn_requested"]
    assert all("NOTIFY=FAILURE" in line for line in smtp.envelopes[1:])
    token = re.search(r"ENVID=(joju-[0-9]+-[a-f0-9]{32})", smtp.envelopes[0])[1]
    assert token not in result.text
    report = (f"Original-Envelope-Id: {token}\r\nReporting-MTA: dns; mail.example.test\r\n\r\n"
              "Final-Recipient: rfc822; buyer@example.test\r\nAction: failed\r\nStatus: 5.1.1\r\n")
    target = PREFIX + f"/email/deliveries/{item['id']}/bounces"
    other, _ = permit(register(app, "other@example.test"))
    assert client.post(target, headers=other, json={"report": report}).status_code == 404
    for bad in [report.replace(token, "invalid"), report.replace("buyer@", "other@"), report.replace("5.1.1", "4.1.1"),
                report.replace("failed", "delayed"), "x" * 32769]:
        assert client.post(target, headers=auth, json={"report": bad}).status_code == 422
    for _ in range(2):
        response = client.post(target, headers=auth, json={"report": report})
        assert response.status_code == 200 and response.json["status"] == "bounced"
    ledger = client.get(PREFIX + "/email/deliveries?status=bounced", headers=auth)
    assert ledger.json["items"][0]["failures"]["buyer@example.test"] == "5.1.1"
    with app.app_context():
        assert Attempt.query.filter_by(event_type="email.bounced").count() == 1
        assert Attempt.query.filter_by(event_type="email.failed").count() == 1


def test_isolated_sandbox_uses_inbox_and_events_for_all_outcomes(app, monkeypatch):
    client = app.test_client()
    monkeypatch.setattr(company_smtp, "authenticated", lambda *a, **k: pytest.fail("sandbox opened SMTP"))
    session, other = begin(client), begin(client)
    for recipient, status in [("buyer", "accepted"), ("fail", "failed"), ("unknown", "unknown")]:
        data = dict(PAYLOAD, recipient=f"{recipient}@example.test", link=True)
        token = {**session, "Idempotency-Key": "sandbox-" + recipient}
        sent = client.post(WORK + "/invoices/send", json=data, headers=token)
        assert sent.status_code == 201 and sent.json["delivery"]["status"] == status, sent.text
        assert client.get(sent.json["pdf_url"], headers=token).data.startswith(b"%PDF")
        assert client.post(WORK + "/invoices/send", json=data, headers=token).json == sent.json
    mailbox = client.get(ROOT + "/inbox", headers=session).json["items"]
    assert len(mailbox) == 3 and all("sandbox.invalid" in item["body"] for item in mailbox)
    events = client.get(ROOT + "/events", headers=session).json["items"]
    assert {item["type"] for item in events} >= {"invoice.sent", "email.failed", "email.unknown"}
    for name in ("/inbox", "/events"):
        assert client.get(ROOT + name, headers=other).json["items"] == []
    assert client.get(WORK + "/webhooks", headers=session).status_code == 404
    with app.app_context():
        assert Delivery.query.count() == Invoice.query.count() == PublicLink.query.count() == 0


def test_webhook_api_activation_isolation_rotation_replay_and_revocation(app, inbox):
    owner = register(app)
    auth, _ = permit(owner)
    observer, _ = custom(owner, "get_webhooks", "get_webhooks_endpoint_id_deliveries")
    foreign, _ = permit(register(app, "second@example.test"))
    client = app.test_client()
    data = {"url": URL, "events": ["customer.created", "product.created"]}
    assert client.post(HOOKS, headers=observer, json=data).status_code == 403
    assert owner.post("/api/webhooks", json=data).status_code == 404
    invalid = ({"url": "http://unsafe.example.test/hook"}, {"events": ["legacy.invalid"]},
               {"events": ["customer.created", "customer.created"]})
    for patch in invalid:
        assert client.post(HOOKS, headers=auth, json={**data, **patch}).status_code == 422
    result = client.post(HOOKS, headers=auth, json=data)
    assert result.status_code == 201, result.text
    assert "no-store" in result.headers["Cache-Control"] and URL not in result.text
    secret = result.json.pop("secret")
    assert not result.json["active"]
    assert client.post(HOOKS, headers=auth, json=data).status_code == 409
    path = HOOKS + "/" + str(result.json["id"])
    detail = client.get(path, headers=auth)
    listing = client.get(HOOKS, headers=observer)
    assert listing.json == [detail.json] and secret not in listing.text and URL not in listing.text
    first = {"version": detail.json["version"]}
    assert client.post(path + "/test", headers=auth, json=first).status_code == 200
    assert client.post(path + "/test", headers=auth, json=first).status_code == 409
    with app.app_context():
        assert dispatch() == 1
    detail = client.get(path, headers=auth).json
    assert detail["active"] and detail["version"] > first["version"]
    second = {"version": detail["version"]}
    for target in (path, path + "/deliveries"):
        assert client.get(target, headers=foreign).status_code == 404
    assert client.post(path + "/rotate", headers=observer, json=second).status_code == 403
    assert client.post(path + "/rotate", headers=auth, json=first).status_code == 409
    owner.post("/api/customers", json={"name": "Alpine AG", "external_id": "crm-75"})
    with app.app_context():
        assert dispatch() == 1
    history = path + "/deliveries"
    page = client.get(history + "?limit=1", headers=observer).json
    assert page["items"][0]["event_type"] == "webhook.test"
    entry, = client.get(history + "?after_id=" + str(page["next_after_id"]), headers=observer).json["items"]
    assert entry["event_type"] == "customer.created" and entry["status"] == "delivered"
    replay = f"{history}/{entry['id']}/replay"
    assert client.post(replay, headers=foreign, json=second).status_code == 404
    assert client.post(replay, headers=observer, json=second).status_code == 403
    queued = client.post(replay, headers=auth, json=second)
    assert queued.status_code == 200
    with app.app_context():
        assert dispatch() == 1
    assert inbox[1] == inbox[2] and inbox[1][0] == secret
    assert client.post(replay, headers=auth, json=second).status_code == 409
    assert client.get(history, headers=auth).json["items"][-1]["replays"] == 1
    edited = client.patch(path, headers=auth, json={"version": queued.json["version"], "events": ["email.failed"]})
    assert edited.status_code == 200 and edited.json["events"] == ["email.failed"]
    version = {"version": edited.json["version"]}
    assert client.post(replay, headers=auth, json=version).status_code == 409
    rotated = client.post(path + "/rotate", headers=auth, json=version)
    assert rotated.status_code == 200 and rotated.json["secret"] != secret and not rotated.json["active"]
    assert rotated.json["secret"] not in owner.get("/settings/webhooks").text
    assert client.delete(path, headers=auth, json={"version": rotated.json["version"]}).status_code == 204
    with app.app_context():
        assert Attempt.query.count() == Endpoint.query.count() == 0


def test_customer_product_events_for_editor_and_imports(app, inbox):
    owner = register(app)
    auth, _ = permit(owner)
    subscribe(app, owner)
    client = app.test_client()
    expected = ["webhook.test"]
    for group in ("customer", "product"):
        source = {"external_id": "external-1", "name": "Original"}
        if group == "product":
            source.update(price="80.00", sku="sku-5")
        endpoint = f"/{group}s"
        sent = client.post(PREFIX + endpoint + "/upsert", headers=auth, json=source)
        assert sent.status_code in (200, 201), sent.text
        assert client.post(PREFIX + endpoint + "/upsert", headers=auth, json=source).status_code == 200
        path = "/api" + endpoint + "/" + str(sent.json["id"])
        assert owner.put(path, json={"name": "Revised"}).status_code == 200
        assert owner.delete(path).status_code == 200
        assert owner.post(path + "/restore").status_code == 200
        expected.extend(group + "." + action for action in ("created", "updated", "archived", "restored"))
    with app.app_context():
        dispatch()
    assert [json.loads(raw)["type"] for _, raw in inbox] == expected
    assert all(b"external-1" not in body for _, body in inbox)
