"""Public, account-independent OpenAPI contract for Joju."""

from .public_urls import public_origin
from .finance import PRECISIONS
from .i18n import DATE_FORMATS, LANGUAGES
from .validation import LENGTHS


def _ref(name):
    return {"$ref": "#/components/schemas/" + name}


def _strings(*names):
    return {name: {"type": "string", "maxLength": LENGTHS.get(name, 160)} for name in names}


def _input(required, properties):
    return {"type": "object", "required": required, "properties": properties, "additionalProperties": False}


def _schemas():
    name = {"type": "string", "pattern": r"\S", "maxLength": 160}
    decimal = {"type": "string", "pattern": r"^[0-9]{1,9}(\.[0-9]{1,4})?$"}
    percentage = {"type": "string", "pattern": r"^([0-9]{1,2}(\.[0-9]{1,3})?|100(\.0{1,3})?)$"}
    money = {"type": "string", "pattern": r"^[0-9]{1,15}(\.[0-9]{1,3})?$",
             "description": "Amount in invoice currency. Use 0 decimal places for ISK and JPY, up to 3 for KWD and 2 otherwise."}
    customer = _input(["name"], {
        "name": name, **_strings("address", "postal_code", "city", "contact", "phone", "tax_id"),
        "email": {"type": "string", "format": "email", "maxLength": 254},
        "country": {"type": "string", "pattern": "^[A-Z]{2}$"},
    })
    item = _input(["name", "price"], {
        "name": name, **_strings("description", "unit"), "price": decimal,
        "quantity": {**decimal, "default": "1", "not": {"pattern": r"^0+(\.0+)?$"}},
        "discount": {**percentage, "default": "0"},
        "tax": {**percentage, "description": "Percentage. Omit both tax and taxes for company defaults. Use 0 for no tax."},
        "taxes": {"type": "array", "maxItems": 10,
                  "description": "Distinct named rates on the same base. Combined rate cannot exceed 100%.",
                  "items": _input(["name", "rate"], {
                      "name": {**name, "maxLength": 100, "description": "Single-line tax name."},
                      "rate": percentage,
                  })},
    })
    fields = {
        **_strings("title", "reference", "notes", "conditions"),
        "currency": {"type": "string", "enum": list(PRECISIONS)},
        "language": {"type": "string", "enum": list(LANGUAGES)},
        "date_format": {"type": "string", "enum": list(DATE_FORMATS)},
        "issue_date": {"type": "string", "format": "date", "description": "Defaults to today in Europe/Zurich."},
        "due_date": {"type": "string", "format": "date", "description": "Must agree with terms if both are set."},
        "terms": {"type": "integer", "minimum": 0, "maximum": 3650, "description": "Days from issue to due date."},
        "tax_inclusive": {"type": "boolean", "default": False},
        "discount_type": {"type": "string", "enum": ["percent", "fixed"], "default": "percent"},
        "discount": {**money, "description": "0 to 100 percent with up to 3 decimals, or a fixed amount in invoice currency."},
        "shipping": money,
    }
    create = _input(["customer", "items"], {
        **fields, "customer": _ref("Customer"),
        "items": {"type": "array", "minItems": 1, "maxItems": 1000, "items": _ref("LineItem")},
        "issue": {"type": "boolean", "default": False, "description": (
            "True immediately finalizes a new invoice and requires issuing permission. "
            "Leave false to create a draft for review and issuance in Joju. Neither option sends email."
        )},
    })
    # Users may edit or clear draft fields in Joju, so creation requirements
    # such as the positive quantity and nonempty name do not apply on GET.
    text = {"type": "string"}
    amounts = ("subtotal", "discount", "shipping", "tax", "total", "paid", "balance", "invoice_total", "reminder_fees", "credited", "refunded", "refundable")
    invoice = {
        "type": "object", "required": ["id", "number", "state", "status", "currency", "totals", "pdf_url"],
        "properties": {
            **fields, "id": {"type": "integer"}, "number": {"type": "string"}, "version": {"type": "integer"},
            "state": {"type": "string", "enum": ["draft", "issued", "cancelled"]},
            "status": {"type": "string"}, "filing": {"type": "string"}, "reminder_count": {"type": "integer"},
            "payment_state": {"type": ["string", "null"], "enum": ["paid", "partial", "open", None],
                              "description": "Progress including reminder fees. Null for drafts and cancellations."},
            "is_overdue": {"type": "boolean", "description": "Past the due date with a positive balance."},
            "customer": {"type": "object", "properties": dict.fromkeys(customer["properties"], text)},
            "items": {"type": "array", "items": {"type": "object", "properties": {
                **item["properties"], "name": text, "quantity": decimal,
            }}},
            "payment_reference": {"type": ["object", "null"], "properties": {
                "type": {"type": "string", "enum": ["NON", "QRR", "SCOR"]},
                "number": text, "value": text, "display": text,
            }},
            "totals": {"type": "object", "properties": {
                **dict.fromkeys(amounts, text), "lines": {"type": "array", "items": text},
                "taxes": {"type": "array", "items": {"type": "object", "properties": {
                    "name": text, "rate": text, "amount": text,
                }}},
            }},
            "pdf_url": {"type": "string", "format": "uri-reference", "description": "Relative URL. Use the same API key."},
            "reminders_url": {"type": "string", "format": "uri-reference"},
        },
    }
    return {"Customer": customer, "LineItem": item, "CreateInvoice": create, "Invoice": invoice,
            "Error": {"type": "object", "required": ["error"], "properties": {"error": {"type": "string"}}}}


def _json(description, schema="Invoice"):
    return {"description": description, "content": {"application/json": {"schema": _ref(schema)}}}


def invoice_api_schema():
    """Build a fresh document without consulting a session, API key or database."""
    from .extended_schema import extend

    errors = {
        "401": _json("Missing or invalid API key.", "Error"),
        "403": _json("Key lacks invoice scope or required permission.", "Error"),
        "422": _json("Validation failed. Check the fields and company payment settings.", "Error"),
        "429": _json("Rate limit exceeded. Wait before retrying.", "Error"),
    }
    by_id = [{"name": "id", "in": "path", "required": True,
              "schema": {"type": "integer", "minimum": 1, "maximum": 2147483647}}]
    read_errors = {**errors, "404": _json("No invoice with this ID belongs to this key.", "Error")}
    create = {
        "operationId": "createInvoice", "summary": "Create an invoice draft or explicitly issue a new invoice",
        "description": (
            "Creates a real invoice and allocates its number. "
            "The business controls branding, payment details and Swiss QR settings. "
            "Send decimal values as strings with a period. Limit 60 requests per minute."
        ),
        "parameters": [{
            "name": "Idempotency-Key", "in": "header", "required": True,
            "description": "Unique per invoice. For retries use the same API key, header and unchanged JSON values.",
            "schema": {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{1,128}$"}, "example": "order-2048",
        }],
        "requestBody": {"required": True, "content": {"application/json": {
            "schema": _ref("CreateInvoice"),
            "example": {
                "customer": {"name": "Example Studio", "country": "CH"},
                "currency": "CHF", "terms": 30, "reference": "Order 2048", "issue": False,
                "items": [{"name": "Design", "quantity": "2", "unit": "h", "price": "120.00", "tax": "8.1"}],
            },
        }}},
        "responses": {
            "201": {**_json("Invoice created."), "headers": {"Location": {"schema": {"type": "string"}}}},
            "200": _json("Retry of a prior request. Returns the current invoice."),
            "400": _json("Invalid JSON.", "Error"),
            "409": _json("Idempotency key reused with different data or write conflict.", "Error"),
            "413": _json("Request too large.", "Error"), "415": _json("Expected application/json.", "Error"),
            **errors,
        },
    }
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Joju API", "version": "1.1.0",
                 "description": "Choose a separate, company-specific bearer key for each purpose in Settings. "
                                "Invoice keys access only invoices they created. Use the indicated key for each "
                                "operation. Keep secrets, private files and bank data out of prompts and logs."},
        "externalDocs": {"url": public_origin() + "/api-docs?lang=en"},
        "servers": [{"url": public_origin()}],
        "security": [{"invoiceKey": []}],
        "components": {
            "securitySchemes": {"invoiceKey": {
                "type": "http", "scheme": "bearer",
                "description": "Server-side invoice key from Settings → API keys. Keep it out of URLs, prompts and client code.",
            }},
            "schemas": _schemas(),
        },
        "paths": {
            "/api/v1/invoices": {"post": create},
            "/api/v1/invoices/{id}": {"get": {
                "operationId": "getInvoice", "summary": "Read an invoice and its outstanding balance",
                "description": "Limit 120 requests per minute.", "parameters": by_id,
                "responses": {"200": _json("Current invoice."), **read_errors},
            }},
            "/api/v1/invoices/{id}/pdf": {"get": {
                "operationId": "downloadInvoicePdf", "summary": "Download an invoice PDF",
                "description": "May contain private payment information and attachments. Limit 30 requests per minute.",
                "parameters": by_id,
                "responses": {"200": {"description": "Current PDF.", "content": {"application/pdf": {
                    "schema": {"type": "string", "format": "binary"}
                }}}, **read_errors},
            }},
        },
    }
    extend(spec)
    from .assistant_schema import extend_assistant
    extend_assistant(spec)
    from .public_api_examples import examples
    examples(spec)
    from .webhook_schema import callback_contract
    spec["webhooks"] = callback_contract()
    from .api_permissions import describe_permissions
    return describe_permissions(spec)
