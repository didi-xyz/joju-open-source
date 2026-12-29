"""OpenAPI for scoped discovery, previews and the review queue."""

from .assistant_records import RESOURCES, STATES


def extend_assistant(spec):
    schemas = spec["components"]["schemas"]
    spec["components"]["securitySchemes"]["assistantKey"] = {
        "type": "http",
        "scheme": "bearer",
        "description": "Assistant key for one company. The owner selects read and proposal permissions independently.",
    }
    ident = {"type": "integer", "minimum": 1}
    string = {"type": "string"}
    date = {"type": "string", "format": "date"}
    customer = schemas["Customer"]
    amount = {"type": "string", "pattern": r"^[0-9]+(\.[0-9]{1,4})?$"}

    def obj(properties, required=()):
        return {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        }

    def variant(action, data):
        return obj({"action": {"type": "string", "const": action}, "data": data}, ("action", "data"))

    creation = schemas["CreateInvoice"]["properties"]
    doc = obj(
        {
            k: creation[k]
            for k in (
                "customer",
                "language",
                "reference",
                "notes",
                "issue_date",
                "due_date",
                "currency",
                "terms",
                "tax_inclusive",
            )
        }
        | {"customer_id": ident, "items": {**creation["items"], "maxItems": 100}},
        ("items",),
    )
    doc["oneOf"] = [{"required": ["customer"]}, {"required": ["customer_id"]}]
    source = {"id": ident, "version": ident}
    payment = {
        **source,
        "method": string,
        "date": date,
        "currency": creation["currency"],
        "amount": amount,
        "reference": string,
    }
    schemas["ProposalInput"] = {
        "oneOf": [
            variant("invoice", doc),
            variant("quote", doc),
            variant(
                "customer",
                obj(
                    {**customer["properties"], "currency": creation["currency"], "terms": creation["terms"]},
                    ("name",),
                ),
            ),
            variant(
                "product",
                obj(
                    {
                        k: v
                        for k, v in schemas["LineItem"]["properties"].items()
                        if k not in ("discount", "quantity")
                    },
                    ("name", "price"),
                ),
            ),
            variant("reminder", obj(source, source)),
            variant("convert_quote", obj(source, source)),
            variant("payment", obj(payment, payment)),
        ]
    }
    schemas["ProposalStatus"] = obj(
        {
            "id": ident,
            "result_id": {"type": ["integer", "null"]},
            "action": string,
            "state": {"enum": ["pending", "approved", "rejected", "expired"]},
        },
        ("id", "result_id", "action", "state"),
    )

    def param(name, schema, where="query"):
        return {"name": name, "schema": schema, "in": where, "required": where != "query"}

    def response(description, schema):
        return {"description": description, "content": {"application/json": {"schema": schema}}}

    def add(path, op, summary, schema, parameters=(), post=False, description=""):
        replies = {"200": response("OK", schema)}
        for code in ("401", "403", "404", "409", "422", "429"):
            replies[code] = response(
                "Check the error before retrying.", {"$ref": "#/components/schemas/Error"}
            )
        entry = {
            "operationId": op,
            "summary": summary,
            "security": [{"assistantKey": []}],
            "responses": replies,
            "parameters": list(parameters),
            "tags": ["Automations"],
        }
        if description:
            entry["description"] = description
        if post:
            entry["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ProposalInput"}}},
            }
        spec["paths"]["/api/v1/assistant" + path] = {"post" if post else "get": entry}
        return replies

    from .integrations import ASSISTANT_PERMISSIONS
    from .public_api_schema import _ref
    optional_text = {"type": ["string", "null"]}
    money = {"type": "string", "description": "Decimal amount as a string."}
    optional_id = {"type": ["integer", "null"]}

    def result(name, properties, *required):
        schemas[name] = {"type": "object", "properties": properties, "required": list(required or properties)}
        return _ref(name)

    common = schemas["Invoice"]["properties"]
    record_types = [
        result("AssistantDocument", {
            **{k: common[k] for k in ("id", "version", "state", "status", "issue_date", "due_date", "filing",
                                      "number", "is_overdue", "payment_state", "currency", "reminder_count", "totals")},
            "kind": {"enum": ["invoice", "quote"]}, "reference": string, "updated_at": {"type": "string", "format": "date-time"},
            "customer": {"type": ["object", "null"], "properties": {"name": string}},
            "quote_stage": optional_text, "quote_decision": optional_text, "delivery_status": string,
        }, "id", "kind", "number", "version", "totals"),
        result("AssistantCustomer", {**dict.fromkeys(customer["properties"], string),
                                     "id": ident, "terms": creation["terms"], "currency": creation["currency"]}),
        result("AssistantProduct", {"id": ident, "name": string, "description": string, "price": money, "unit": string,
                                    "inherit_tax": {"type": "boolean"}, "tax": money,
                                    "taxes": schemas["LineItem"]["properties"]["taxes"]}),
        result("AssistantProject", {"id": ident, "name": string, "customer": string, "status": string,
                                    "budget_minutes": optional_id}),
        result("AssistantTime", {"id": ident, "project_id": ident, "day": date, "description": string,
                                 "seconds": optional_id, "billable": {"type": "boolean"}, "billed": {"type": "boolean"}}),
        result("AssistantReceipt", {"id": ident, **dict.fromkeys(("merchant", "period", "day", "amount", "vat",
                                                                  "currency", "category"), optional_text)}),
        result("AssistantExpense", {"id": ident, "start_date": date, "end_date": optional_text, "label": string,
                                    "amount": money, "currency": string, "vat": optional_text, "frequency": string,
                                    "category": string, "supplier": string}),
        result("AssistantPayment", {"id": ident, "invoice_id": ident, "number": string, "date": date, "currency": string,
                                    "amount": money, "recorded_at": {"type": "string", "format": "date-time"},
                                    "reverses_id": optional_id}),
    ]
    proposal = schemas["ProposalInput"]["oneOf"]
    checked = {v["properties"]["action"]["const"]: v["properties"]["data"] for v in proposal}
    preview = {"anyOf": [
        result("DocumentPreview", {**{k: common[k] for k in ("items", "currency", "terms", "language", "reference",
                                                             "issue_date", "due_date", "totals", "tax_inclusive", "notes")},
                                   "customer": {"type": "object", "properties": {
                                       **dict.fromkeys(customer["properties"], string), "id": ident}}}),
        result("CustomerPreview", {**dict.fromkeys(customer["properties"], string),
                                   "currency": string, "terms": creation["terms"]}, "name"),
        checked["product"],
        result("PaymentPreview", {**checked["payment"]["properties"], "name": string, "number": string, "balance": money}),
        result("ExistingDocumentPreview", {"id": ident, "version": ident, "name": string, "number": string,
                                           "currency": string, "amount": money, "fee": money,
                                           **schemas["ReminderDefault"]["properties"]},
               "id", "version", "name", "number", "currency", "amount"),
    ]}
    add(
        "",
        "assistantPermissions",
        "Check permissions and amount limits",
        obj(
            {
                "permissions": {"type": "array", "items": {"enum": list(ASSISTANT_PERMISSIONS)}},
                "max_amount": {"type": ["string", "null"]},
                "currency": {"type": ["string", "null"]},
                "review_required": {"const": True},
            }, ("permissions", "max_amount", "currency", "review_required")
        ),
    )
    add(
        "/records/{resource}",
        "searchBusinessRecords",
        "Search permitted records in one company",
        obj(
            {
                "items": {"type": "array", "items": {"anyOf": record_types}},
                "next": {"type": ["integer", "null"]},
                "as_of": date,
            }, ("items", "next", "as_of")
        ),
        [
            param("resource", {"enum": list(RESOURCES)}, "path"),
            param("id", ident),
            param("limit", {**ident, "maximum": 100}),
            param("after", {"type": "integer", "minimum": 0}),
            param("q", {**string, "minLength": 1, "maxLength": 100}),
            param("currency", creation["currency"]),
            param("status", {"enum": list(STATES)}),
            param("filing", {"enum": ["active", "archived", "all"]}),
            param("start", date),
            param("end", date),
            param("project_id", ident),
            param("unbilled", {"type": "boolean"}),
        ],
        description="Use next as after until null. Status and filing filter invoices or quotes. Dates filter issue, work, purchase, expense start or payment days. Use project_id and unbilled for time only. Each resource requires explicit read permission. Time requires projects.",
    )
    add(
        "/preview",
        "previewProposal",
        "Calculate and validate without saving or reserving a number",
        obj({"saved": {"const": False}, "action": {"enum": list(checked)}, "preview": preview},
            ("saved", "action", "preview")),
        post=True,
    )
    state = {"$ref": "#/components/schemas/ProposalStatus"}
    replies = add(
        "/requests",
        "proposeForApproval",
        "Submit for human approval in Joju",
        state,
        [param("Idempotency-Key", {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{1,128}$"}, "header")],
        post=True,
        description="Only a workspace administrator can approve in Joju. No email is sent. Pending requests expire after 14 days.",
    )
    replies["201"] = response("Awaiting review", state)
    add(
        "/requests/{id}",
        "checkProposal",
        "Check a request submitted by this connection",
        state,
        [param("id", ident, "path")],
    )
