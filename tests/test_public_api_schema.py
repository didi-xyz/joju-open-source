"""Exercise the public contract against Joju's private, local test database."""
import json
import re

from app.integrations import _CUSTOMER_FIELDS, _INVOICE_FIELDS, _ITEM_FIELDS
from app.public_api_schema import invoice_api_schema
from test_integrations import INVOICES, application, headers, new_key, register  # noqa: F401


def test_contract_is_static_and_matches_allowed_request_fields():
    spec = json.loads(json.dumps(invoice_api_schema()))
    assert spec["openapi"] == "3.1.0"
    assert spec["servers"] == [{"url": "https://joju.invalid"}]
    assert spec["security"] == [{"invoiceKey": []}]
    assert spec["components"]["securitySchemes"]["invoiceKey"]["scheme"] == "bearer"
    assert {INVOICES, INVOICES + "/{id}", INVOICES + "/{id}/pdf"} <= set(spec["paths"])
    assert not re.search(r"joju_[a-f0-9]{10}_", json.dumps(spec))
    schemas = spec["components"]["schemas"]
    for name, expected in (
        ("Customer", _CUSTOMER_FIELDS), ("LineItem", _ITEM_FIELDS),
        ("CreateInvoice", _INVOICE_FIELDS | {"items", "customer", "issue"}),
    ):
        assert set(schemas[name]["properties"]) == expected
        assert schemas[name]["additionalProperties"] is False
    assert schemas["CreateInvoice"]["properties"]["issue"]["default"] is False
    assert schemas["CreateInvoice"]["properties"]["items"]["maxItems"] == 1000
    for target in re.findall(r'"\$ref": "([^"]+)"', json.dumps(spec)):
        assert target.removeprefix("#/components/schemas/") in schemas


def test_every_public_route_has_an_operation_and_access_scope(application):
    spec = application.test_client().get("/openapi.json").json
    registered = set()
    for rule in application.url_map.iter_rules():
        if not rule.rule.startswith("/api/v1/"):
            continue
        paths = [rule.rule]
        if "<extension>" in rule.rule:
            paths = [rule.rule.replace("<extension>", suffix) for suffix in ("pdf", "xlsx")]
        for path in paths:
            path = re.sub(r"<int:(invoice_id|import_id|request_id)>", "{id}", path)
            path = path.replace("<int:reminder_id>", "{reminder_id}").replace("<resource>", "{resource}")
            registered.update((path, method.lower()) for method in rule.methods - {"OPTIONS", "HEAD"})
    endpoints = set()
    ids = set()
    scopes = {"invoices": "invoiceKey", "bank-imports": "bankKey", "payroll": "payrollKey",
              "receipts": "receiptUploadKey", "reports": "reportsKey", "expenses": "expensesKey",
              "assistant": "assistantKey"}
    for path, methods in spec["paths"].items():
        assert path.startswith("/api/v1/")
        for method, operation in methods.items():
            endpoints.add((path, method))
            assert operation["operationId"] not in ids
            ids.add(operation["operationId"])
            scope = scopes[path.split("/")[3]]
            assert operation.get("security", spec["security"]) == [{scope: []}]
            assert operation["x-key-scope"]
            if scope != "assistantKey":
                assert operation["x-permission"] == operation["operationId"]
            for code, part in [("request", operation.get("requestBody", {})), *operation["responses"].items()]:
                if code == "request" or code.startswith("2"):
                    for mime, media in part.get("content", {}).items():
                        if mime in {"application/json", "multipart/form-data"}:
                            assert "schema" in media and "example" in media, (method, path, code)
            assert spec["components"]["securitySchemes"][scope]["scheme"] == "bearer"
            assert {"401", "403", "422", "429"} <= operation["responses"].keys()
            assert set(re.findall(r"{(\w+)}", path)) == {
                p["name"] for p in operation["parameters"] if p["in"] == "path" and p["required"]
            }
            if method in {"post", "delete"}:
                content = operation["requestBody"]["content"]
                expected = "multipart/form-data" if scope in {"bankKey", "receiptUploadKey"} else "application/json"
                assert expected in content
    assert endpoints == registered


def test_webhook_contract_matches_delivery_envelope():
    from app.webhook_events import EVENTS, TEST, envelope
    from app.webhook_transport import new_secret, sign_headers

    callback = invoice_api_schema()["webhooks"]["businessEvent"]["post"]
    assert callback["security"] == []
    example = callback["requestBody"]["content"]["application/json"]
    schema = example["schema"]
    assert set(schema["properties"]["type"]["enum"]) == EVENTS | {TEST}
    payload = example["example"]
    raw = envelope(payload["workspace_id"], payload["type"], payload["data"])["payload"].encode()
    body = json.loads(raw)
    assert set(body) == set(payload) == set(schema["required"])
    assert re.fullmatch(schema["properties"]["id"]["pattern"], body["id"])
    signed = sign_headers(new_secret(), body["id"], raw, 1730000000)
    assert {p["name"] for p in callback["parameters"] if p["required"]} <= {k.lower() for k in signed}


def test_extended_contract_matches_reminder_expense_and_camt_payloads(application):
    from test_business_api import COSTS, RENT, credentials
    from test_integrations import BODY
    from test_reconciliation import SAMPLE, invoice, profile, upload

    owner = register(application)
    schemas = invoice_api_schema()["components"]["schemas"]

    def check(name, data):
        schema = schemas[name]
        assert set(schema["required"]) <= data.keys() <= schema["properties"].keys()

    profile(owner)
    invoice(owner)
    bank = credentials(owner, "bank")
    preview = upload(owner, SAMPLE, auth=bank)
    check("BankPreview", preview)
    check("BankRow", preview["rows"][0])
    check("BankInvoice", preview["invoices"][0])
    posted = upload(owner, SAMPLE, token=preview["token"], auth=bank)
    check("BankDetails", posted)
    check("BankRow", posted["rows"][0])
    check("BankImport", owner.get("/api/v1/bank-imports", headers=bank).json[0])

    expenses = credentials(owner, "expenses")
    check("CreateExpense", RENT)
    check("ExpenseId", owner.post(COSTS, headers=expenses, json=RENT).json)
    monthly = owner.get(COSTS + "?month=2026-01&currency=CHF", headers=expenses).json
    check("MonthlyExpenses", monthly)
    check("ExpenseOccurrence", monthly["rows"][0])

    key = credentials(owner, "invoices", can_issue=True)
    doc = owner.post(INVOICES, headers=key, json={**BODY, "issue": True}).json
    current = owner.get(doc["reminders_url"], headers=key).json
    check("ReminderHistory", current)
    check("ReminderDefault", current["defaults"][0])
    letter = owner.post(doc["reminders_url"], headers=key, json={"level": 1, "version": doc["version"]}).json
    check("Reminder", letter)


def test_contract_example_creates_only_a_draft_and_retries_safely(application):
    owner = register(application)
    key, _ = new_key(owner)
    client = application.test_client()
    spec = invoice_api_schema()
    create = spec["paths"][INVOICES]["post"]
    data = create["requestBody"]["content"]["application/json"]["example"]
    assert data["issue"] is False
    parameter, = create["parameters"]
    assert parameter["required"] and parameter["name"] == "Idempotency-Key"
    assert re.fullmatch(parameter["schema"]["pattern"], parameter["example"])
    auth = headers(key, order=parameter["example"])
    response = client.post(INVOICES, headers=auth, json=data)
    assert response.status_code == 201
    invoice = response.json
    assert invoice["state"] == "draft" and invoice["totals"]["total"] == "259.44"
    contract = spec["components"]["schemas"]["Invoice"]
    assert set(contract["required"]) <= invoice.keys() <= contract["properties"].keys()
    for field in ("customer", "payment_reference", "totals"):
        assert invoice[field].keys() <= contract["properties"][field]["properties"].keys()
    assert invoice["items"][0].keys() <= contract["properties"]["items"]["items"]["properties"].keys()
    for suffix, link in (("", response.headers["Location"]), ("/pdf", invoice["pdf_url"])):
        path = INVOICES + "/{id}" + suffix
        assert path.format(id=invoice["id"]) == link
        assert client.get(link).status_code == 401
        result = client.get(link, headers=auth)
        assert result.status_code == 200
        assert result.mimetype in spec["paths"][path]["get"]["responses"]["200"]["content"]
    for body, status in ((data, 200), ({**data, "terms": 45}, 409), ({**data, "issue": True}, 403)):
        assert str(status) in create["responses"]
        assert client.post(INVOICES, headers=auth, json=body).status_code == status
    issue_key, _ = new_key(owner, can_issue=True)
    issued = client.post(INVOICES, headers=headers(issue_key), json={**data, "issue": True})
    assert issued.status_code == 201 and issued.json["state"] == "issued"
