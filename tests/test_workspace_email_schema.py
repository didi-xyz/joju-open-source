"""Exercise the examples published to workspace API clients against the local SMTP fixture."""

from test_backend import app, register  # noqa: F401
from test_company_delivery import connect, smtp  # noqa: F401
from test_workspace_api import permit

from app.workspace_api import PREFIX

DOCUMENT = "/invoices/{invoice_id}"
DELIVERY = DOCUMENT + "/delivery"
PREVIEW = DELIVERY + "/preview"
REMINDER = DOCUMENT + "/reminders/{reminder_id}"


def test_workspace_email_contract(app):  # noqa: F811
    spec = app.test_client().get("/api-docs/workspace.json").json
    paths = spec["paths"]
    send = paths[DELIVERY]["post"]
    preview = paths[PREVIEW]["post"]
    assert preview["requestBody"] == send["requestBody"]
    assert send["requestBody"]["required"]
    schema = send["requestBody"]["content"]["application/json"]["schema"]
    assert schema["required"] == ["version"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {
        "version", "last_delivery_id", "sender", "recipient", "additional_to", "link", "subject", "body", "reminder_id", "cc", "bcc",
    }
    assert "Idempotency-Key" not in {p["name"] for p in preview["parameters"]}
    key = next(p for p in send["parameters"] if p["name"] == "Idempotency-Key")
    assert key["required"] and key["in"] == "header" and key["schema"]["minLength"] == 8
    assert {"200", "401", "403", "409", "413", "422", "429"} <= send["responses"].keys()
    assert {p["name"] for p in paths["/email/deliveries"]["get"]["parameters"]} == {
        "invoice_id", "after_id", "limit", "status",
    }
    for path in (DOCUMENT, REMINDER):
        draft = paths[path + "/email-draft"]["post"]
        assert "message/rfc822" in draft["responses"]["200"]["content"]
    for path in ("/payroll/{slip_id}/delivery", "/payroll/generated/{slip_id}/delivery"):
        restricted = paths[path]["post"]["requestBody"]["content"]["application/json"]["schema"]
        assert set(restricted["properties"]) == set(restricted["required"]) == {"confirm", "last_id"}
        assert restricted["additionalProperties"] is False


def test_workspace_email_examples(app, smtp):  # noqa: F811
    owner = register(app)
    headers, _ = permit(owner)
    headers.pop("Idempotency-Key")
    client = app.test_client()
    spec = client.get("/api-docs/workspace.json").json
    paths = spec["paths"]

    def example(path, method="post"):
        return paths[path][method]["requestBody"]["content"]["application/json"]["example"]

    created = client.post(PREFIX + "/invoices", headers=headers, json=example("/invoices"))
    assert created.status_code == 201
    path = PREFIX + DOCUMENT.format(invoice_id=created.json["id"])
    saved = client.put(path, headers=headers, json=example(DOCUMENT, "put"))
    assert saved.status_code == 200
    issued = client.post(path + "/issue", headers=headers, json=example(DOCUMENT + "/issue"))
    assert issued.status_code == 200
    assert set(spec["components"]["schemas"]["Document"]["required"]) <= issued.json.keys()

    draft = client.post(path + "/email-draft", headers=headers, json=example(DOCUMENT + "/email-draft"))
    assert draft.status_code == 200 and draft.mimetype == "message/rfc822"
    assert connect(owner).status_code == 303
    senders = client.get(PREFIX + "/email/senders", headers=headers).json
    data = example(PREVIEW)
    assert senders["default_sender"] == data["sender"]
    preview = client.post(path + "/delivery/preview", headers=headers, json=data)
    assert preview.status_code == 200, preview.json
    assert preview.json["attachments"][0]["content_type"] == "application/pdf"
    assert not smtp.messages

    key = next(p for p in paths[DELIVERY]["post"]["parameters"] if p["name"] == "Idempotency-Key")
    send_headers = {**headers, "Idempotency-Key": key["example"]}
    result = client.post(path + "/delivery", headers=send_headers, json=example(DELIVERY))
    assert result.status_code == 200 and result.json["status"] == "accepted"
    assert set(result.json) == set(spec["components"]["schemas"]["Delivery"]["required"])
    assert result.json["recipient"] == data["recipient"]
    assert client.get(PREFIX + "/email/deliveries", headers=headers).json["items"] == [result.json]
    assert len(smtp.messages) == 1

    for suffix in ("/delivery", "/delivery/preview", "/email-draft"):
        response = client.post(path + suffix, headers=send_headers, json={"body": "x" * 65536})
        assert response.status_code == 413
