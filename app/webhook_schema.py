"""OpenAPI 3.1 outgoing callback, shared event names with the delivery worker."""
from .public_urls import public_origin
from .webhook_events import EVENTS, TEST


def callback_contract():
    identifier = {"type": "string", "pattern": "^evt_[0-9a-f]{32}$"}
    number = {"type": "integer", "minimum": 1}
    data = {"type": "object", "additionalProperties": False, "properties": {
        "id": number, "invoice_id": number, "reverses_id": number,
    }}
    message = {"type": "object", "required": ["id", "timestamp", "workspace_id", "type", "data"],
               "properties": {"id": identifier, "timestamp": {"type": "string", "format": "date-time"},
                              "workspace_id": number, "type": {"enum": sorted(EVENTS | {TEST})}, "data": data},
               "allOf": [
                   {"if": {"properties": {"type": {"const": TEST}}},
                    "then": {"properties": {"data": {"maxProperties": 0}}},
                    "else": {"properties": {"data": {"required": ["id"]}}}},
                   {"if": {"properties": {"type": {"enum": ["payment.recorded", "payment.reversed", "email.failed",
                                                             "email.unknown", "email.bounced", "credit_note.issued",
                                                             "refund.recorded"]}}},
                    "then": {"properties": {"data": {"required": ["invoice_id"]}}}},
                   {"if": {"properties": {"type": {"const": "payment.reversed"}}},
                    "then": {"properties": {"data": {"required": ["reverses_id"]}}}},
               ]}
    example = {"id": "evt_" + "b" * 32, "timestamp": "2027-04-01T08:30:00Z", "workspace_id": 7,
               "type": "payment.recorded", "data": {"id": 18, "invoice_id": 42}}
    return {"businessEvent": {"post": {
        "operationId": "receiveJojuEvent", "summary": "Receive a signed business event on your server",
        "description": "Verify the HMAC-SHA256 signature over the event ID, Unix timestamp and raw body, "
                       "separated by periods. Check freshness and deduplicate by ID before applying changes. "
                       "A successful test activates the endpoint. No Joju bearer credential is sent.",
        "externalDocs": {"url": public_origin() + "/api-docs#webhooks"},
        "security": [],
        "parameters": [{"name": name, "in": "header", "required": True, "schema": schema}
                       for name, schema in (("webhook-id", identifier),
                                            ("webhook-timestamp", {"type": "string", "pattern": "^[0-9]+$"}),
                                            ("webhook-signature", {"type": "string", "pattern": "^v1,"}))],
        "requestBody": {"required": True, "content": {"application/json": {"schema": message, "example": example}}},
        "responses": {"2XX": {"description": "Receiver acknowledged this event."},
                      "default": {"description": "Retry with the same event ID and a new signature, up to six attempts."}},
    }}}
