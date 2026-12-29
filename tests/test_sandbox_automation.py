"""Exercise actual sandbox HTTP handlers and validate each payload against Workspace OpenAPI."""

import re
from unittest.mock import patch

from app import create_app
from app.extensions import db
from app.models import Invoice, Payment
from test_backend import app  # noqa: F401
from test_contract_examples import validate_example

BASE = "/api/sandbox"
WORK = BASE + "/workspace/v1"


def test_isolated_invoice_to_credit_flow_with_real_schemas(app):
    c = app.test_client()
    spec = c.get("/api-docs/workspace.json").json
    token = c.post(BASE + "/sessions", json={}).json["token"]
    auth = {"Authorization": "Bearer " + token}
    info = c.get(BASE + "/connection", headers=auth)
    assert info.status_code == 200, info.text
    assert info.json["environment"] == "sandbox"
    assert "post_invoices_send" in info.json["permissions"]
    assert "post_webhooks" not in info.json["permissions"]

    def call(path, body=None, *, key=None, code=200):
        method = "post" if body is not None else "get"
        route = next(
            p
            for p in spec["paths"]
            if method in spec["paths"][p] and re.fullmatch(re.sub(r"\{\w+\}", "[0-9]+", p), path.split("?")[0])
        )
        op = spec["paths"][route][method]
        head = auth | ({"Idempotency-Key": key} if key else {})
        if body is not None:
            validate_example(spec, op["requestBody"]["content"]["application/json"]["schema"], body, path)
        r = c.open(WORK + path, method=method.upper(), json=body, headers=head)
        assert r.status_code == code, (path, r.status_code, r.json)
        assert r.headers["X-Request-ID"] and "no-store" in r.headers["Cache-Control"]
        schema = op["responses"][str(code)]
        if "$ref" in schema:
            schema = spec["components"]["responses"][schema["$ref"].split("/")[-1]]
        if r.is_json:
            validate_example(spec, schema["content"]["application/json"]["schema"], r.json, path)
            return r.json
        assert r.mimetype == "application/pdf" and r.data.startswith(b"%PDF")
        return r.data

    customer = call("/customers?external_id=crm-104")[0]
    item = call("/products?sku=DESIGN")[0]
    assert item["price"] == "120" and item["tax"] == "8.1"
    assert call("/payments?invoice_id=1&limit=1")[0]["amount"] == "84.30"
    call("/invoices/1/pdf")
    order = {"customer_id": customer["id"], "items": [{"product_id": item["id"], "quantity": "2"}]}
    with (
        patch("app.company_smtp.authenticated", side_effect=AssertionError("SMTP in sandbox")),
        patch("app.webhook_transport.post", side_effect=AssertionError("Webhook in sandbox")),
    ):
        invoice = call("/invoices/send", order, key="web-order-1", code=201)
        assert invoice["delivery"]["status"] == "accepted"
        assert call("/invoices/send", order, key="web-order-1") == invoice
        conflict = call("/invoices/send", order | {"notes": "Changed"}, key="web-order-1", code=409)
        assert conflict["code"] == "conflict" and conflict["request_id"]
        path = "/invoices/" + str(invoice["invoice_id"])
        call(path + "/pdf")
        doc = call(path)
        assert doc["totals"]["balance"] == "259.44"
        pay = {"amount": "259.44", "version": doc["version"], "reference": "Sample paid"}
        paid = call(path + "/payments", pay, key="payment-1")
        assert paid["payment_state"] == "paid"
        assert call(path + "/payments", pay, key="payment-1")["version"] == paid["version"]
        credit = {
            "version": paid["version"],
            "reason": "Returned item",
            "lines": [{"position": 1, "amount": "10.81"}],
        }
        call(path + "/credit-notes/preview", credit)
        note = call(path + "/credit-notes", credit, key="credit-1", code=201)
        call(f"/credit-notes/{note['id']}/pdf")
        assert note["refundable"] == "10.81"
        call(
            path + "/refunds",
            {"version": note["version"], "amount": "10.81", "method": "Bank transfer", "reference": "BANK-21"},
            key="refund-1",
            code=201,
        )
        assert call(path + "/credit-notes")["refundable"] == "0.00"
        failed = call("/invoices/send", order | {"recipient": "fail@example.test"}, key="web-order-2", code=201)
        assert failed["delivery"]["status"] == "failed"
        assert len(c.get(BASE + "/inbox", headers=auth).json["items"]) == 2
        events = c.get(BASE + "/events", headers=auth).json["items"]
        event_spec = c.get("/openapi.json").json
        schema = event_spec["webhooks"]["businessEvent"]["post"]["requestBody"]["content"]["application/json"][
            "schema"
        ]
        for event in events:
            validate_example(event_spec, schema, event, event["type"])
        assert {
            "payment.recorded",
            "invoice.sent",
            "invoice.paid",
            "credit_note.issued",
            "refund.recorded",
            "email.failed",
        } <= {e["type"] for e in events}
    assert c.delete(BASE + "/sessions", headers=auth).status_code == 204
    assert c.get(BASE + "/inbox", headers=auth).status_code == 401
    with app.app_context():
        assert not db.session.query(Invoice).count() and not db.session.query(Payment).count()


def test_throttle_response_includes_retry_and_ticket():
    server = create_app(
        {
            "TESTING": True,
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_STORAGE_URI": "memory://",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
        }
    )
    client = server.test_client()
    for _ in range(9):
        r = client.post(BASE + "/sessions", json={})
        if _ < 8:
            assert r.status_code == 201
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    assert r.json["code"] == "rate_limited" and r.json["request_id"] == r.headers["X-Request-ID"]
