"""Workspace documents, payments and SMTP delivery contract."""
from .public_urls import public_origin
from .public_api_schema import _input, _schemas as public_models
from .webhook_events import EVENTS, TEST
from .workspace_catalog_schema import DOCUMENT, DRAFT, SUMMARY, KIND, PAYMENT, TOTALS, DECISION, edit_fields
from .workspace_contract import (
    BOOL, COUNT, CURRENCY, DAY as DATE, DAY_1, DAY_2, FILE, ID, LANG, MONEY, PDF, STAMP, TEXT, TIME, VERSION,
    array, body, download, enum, extra, interval, optional, params, ref, result, row, success, text,
)

ADDRESS = {"type": "string", "format": "email", "maxLength": 254}
LAST = {**COUNT, "description": "Latest attempt ID, or 0 if none. Supply it to detect an intervening attempt."}
LEVEL = interval(1, 3)
STATUS = {**enum("accepted", "failed", "unknown"),
          "description": "Accepted confirms SMTP submission only. If unknown, check the mailbox before resending."}
MAIL_STATUS = {**STATUS, **enum("accepted", "failed", "unknown", "partial", "bounced"),
               "description": "Accepted means SMTP submission only. Partial means one or more addresses failed. "
               "Check failures before contacting anyone again. Bounced indicates a permanent provider notice."}
COPIES = {field: array(ADDRESS, uniqueItems=True, maxItems=10,
                       description="Up to 10 unique extra addresses across additional_to, cc and bcc. Exclude recipient. "
                       "Disable quote approval links before adding copies.") for field in ("additional_to", "cc", "bcc")}
COPIES["additional_to"]["description"] += " These appear alongside recipient in the To header."
SUBSCRIPTIONS = array(enum(*sorted(EVENTS)), minItems=1, uniqueItems=True, maxItems=len(EVENTS))
HOOK = dict(id=2, host="hooks.example.test", events=["invoice.issued", "email.failed"],
            version=1, active=False, created_at=STAMP)
MESSAGE = {
    "subject": {**TEXT, "minLength": 1, "maxLength": 240, "description": "Single line. Omit for the template."},
    "body": {**TEXT, "minLength": 1, "maxLength": 6000, "description": "Plain text. Omit for the template."},
}
KEY = {
    "in": "header", "name": "Idempotency-Key", "required": True,
    "description": "Generate a unique value per intended send. Retry with the same API key, path, JSON "
                   "and value to retrieve the recorded result without sending twice.",
    "schema": {"type": "string", "minLength": 8, "maxLength": 128, "pattern": "^[A-Za-z0-9._:-]{8,128}$"},
    "example": "billing-2027-0142-send-1",
}
ADDRESS_SAMPLE = "billing@example.test"
ATTEMPT = dict(id=81, invoice_id=142, sender=ADDRESS_SAMPLE, recipient="accounts@example.test",
               at=STAMP, reminder_id=None, status="accepted", additional_to=[], subject="Invoice 0142", sent_copy=None, cc=[], bcc=[], failures={}, dsn_requested=False)
ENVELOPE = dict(sender=ADDRESS_SAMPLE, version=3, last_delivery_id=0, subject="Invoice 1042",
                body="Hello,\n\nPlease find invoice 1042 attached. Thank you.")
EXAMPLES = {
    "CompanySenders": dict(connected=True, senders=[ADDRESS_SAMPLE], default_sender=ADDRESS_SAMPLE),
    "Delivery": ATTEMPT, "DeliveryPage": dict(items=[ATTEMPT], next_after_id=None),
    "DeliveryOptions": dict(**ENVELOPE, recipient="office@example.test", senders=[ADDRESS_SAMPLE], link=True, history=[]),
    "DeliveryPreview": dict(**ENVELOPE, recipient="accounts@example.test", link=False,
                            attachments=[dict(name="0142.pdf", content_type=PDF, size=42016)]),
    "PayslipOptions": dict(sender=ADDRESS_SAMPLE, recipient="employee@example.test", last_id=0, history=[]),
    "PayslipResult": dict(id=1, status="accepted"), "Followup": dict(next_date="2027-05-07"),
}


def schemas():
    hook = row(id=ID, host=TEXT, active=BOOL, version=VERSION, events=SUBSCRIPTIONS, created_at=TIME)
    attempt = {"id": ID, "sender": ADDRESS, "at": TIME, "status": STATUS}
    message = {"sender": ADDRESS, "version": VERSION, "last_delivery_id": LAST, "link": BOOL, **MESSAGE}
    default = row(level=LEVEL, title=TEXT, body=TEXT, due_date=DATE)
    letter = row(**default["properties"], id=ID, issued_on=DATE, created_at=TIME, fee=TEXT, previous_fees=TEXT,
                 received=TEXT, balance=TEXT, currency=CURRENCY, number=TEXT, pdf_url=TEXT)
    letter["properties"]["credited"] = TEXT
    return {
        "Error": row(error=TEXT),
        "CompanySenders": row(connected=BOOL, senders=array(ADDRESS), default_sender=optional(ADDRESS)),
        "Delivery": row(**{**attempt, "status": MAIL_STATUS}, invoice_id=ID, recipient=ADDRESS,
                        reminder_id=optional(ID), **COPIES, dsn_requested=BOOL,
                        subject=optional(MESSAGE["subject"]),
                        sent_copy=optional({**enum("saved", "unconfirmed"),
                                           "description": "IMAP copy only. Null if not attempted. Never resend to fix a missing copy."}),
                        failures={"type": "object", "additionalProperties": TEXT,
                                  "description": "Address to SMTP rejection or permanent DSN code."}),
        "InvoiceSendResult": row(invoice_id=ID, number=TEXT, version=VERSION, pdf_url=TEXT, delivery=ref("Delivery")),
        "Webhook": hook,
        "WebhookSecret": row(**hook["properties"], secret={**TEXT, "description": "Only shown once."}),
        "WebhookHistory": row(items=array(row(
            id=ID, event_id=TEXT, event_type=enum(*sorted(EVENTS | {TEST})), created_at=TIME,
            status=enum("pending", "sending", "delivered", "failed"), attempts=COUNT, replays=COUNT,
            last_code=optional(interval(100, 999)), delivered_at=optional(TIME), next_at=optional(TIME))),
            next_after_id=optional(ID)),
        "DeliveryPage": row(items=array("Delivery"), next_after_id=optional(ID)),
        "DeliveryOptions": row(**message, senders=array(ADDRESS), history=array("Delivery"),
                               recipient={"oneOf": [ADDRESS, {"const": ""}]}),
        "DeliveryPreview": extra(row(**message, recipient=ADDRESS, attachments=array(
            row(name=TEXT, content_type=TEXT, size={**COUNT, "description": "Bytes."}))), **COPIES),
        "PayslipOptions": row(sender=ADDRESS, recipient=ADDRESS, last_id=LAST, history=array(row(**attempt))),
        "PayslipResult": row(id=ID, status=STATUS),
        "Followup": row(next_date=optional(DATE)),
        "ReminderList": row(version=VERSION, balance=TEXT, currency=CURRENCY, fees=TEXT, today=DATE,
                            next_level=optional(LEVEL), defaults=array(default), history=array(letter)),
    }


def _body(op, schema, example):
    op["requestBody"] = {"required": True, "content": {"application/json": {"schema": schema, "example": example}}}


def _result(op, summary, description, model):
    if model == "message/rfc822":
        download(op, summary, description, model)
    else:
        result(op, summary, description, model, EXAMPLES[model])


def describe(op, endpoint, method, path):
    if endpoint.startswith("workspace_delivery."):
        _workspace_delivery(op, endpoint.split(".")[1], method)
    elif endpoint in {"api.email_senders", "api.email_deliveries", "api.deliver", "api.delivery_preview",
                    "api.email_draft", "api.reminder_draft", "api.followup", "payroll.pay_delivery"}:
        op["tags"] = ["email"]
        _email(op, endpoint, method)
    elif endpoint == "api.invoices":
        params(op, customer_id=ID, kind=KIND, filing=enum("active", "archived", "trash", "all"), view=enum("compact"))
        result(op, "Find invoices or quotes", "Defaults to active invoices, newest ID first. Set kind=quote for quotes. "
               "Use view=compact to omit contact details and extended options.", "DocumentList", [SUMMARY])
    elif endpoint == "api.new_invoice":
        body(op, {"client_id": {**TEXT, "pattern": "^[a-zA-Z0-9_-]{8,64}$"},
                  "kind": {**KIND, "default": "invoice"}, "customer_id": ID,
                  **{k: v for k, v in edit_fields().items() if k != "version"}},
             {"client_id": "job-2027-0142", "kind": "invoice"})
        empty = dict(DRAFT, version=1, items=[], customer=None,
                     totals={k: [] if isinstance(v, list) else "0.00" for k, v in TOTALS.items()})
        result(op, "Start an invoice or quote draft",
               "Provide a unique client_id or Idempotency-Key header. Include items to apply draft fields immediately. Retry with the same value to retrieve the existing "
               "document. Use the returned id and version to fill in the draft with PUT.", "Document", empty, 201)
        op["responses"]["200"] = success("Existing document for this client_id.", "Document", DRAFT)
    elif endpoint == "api.single_invoice" and method == "GET":
        result(op, "Read an invoice or quote",
               "Check the current version, state, delivery_status and outstanding balance.", "Document", DOCUMENT)
    elif endpoint in ("api.single_invoice", "documents.preview"):
        fields = edit_fields()
        example = {"customer": {"name": "Alpine AG", "email": "office@example.test"},
                   "items": [{"name": "Consulting", "quantity": "2", "price": "120.00"}]}
        if endpoint == "documents.preview":
            body(op, {**fields, "id": ID, "kind": KIND}, example)
            result(op, "Preview a document without saving",
                   "Uses profile defaults. If id identifies an issued document, renders the stored original.",
                   row(html=TEXT, totals=ref("Totals"), warning=TEXT),
                   {"html": "<article>Invoice</article>", "totals": TOTALS, "warning": ""})
        else:
            body(op, {**fields, "version": VERSION}, {"version": 1, **example}, ["version"])
            op["parameters"].append({"name": "X-Joju-Autosave", "in": "header", "schema": enum("1"),
                                     "description": "Return version and totals only."})
            result(op, "Update an invoice or quote draft",
                   "Submit changed fields with the current version. Supply all lines when changing items. "
                   "Customer details are a document snapshot. Use decimal strings for prices and quantities.",
                   {"anyOf": [ref("Document"), row(version=VERSION, totals=ref("Totals"))]}, DRAFT)
    elif endpoint in {"api.issue", "api.mark_sent"}:
        body(op, {"version": VERSION}, {"version": 2 if endpoint == "api.issue" else 3}, ["version"])
        if endpoint == "api.issue":
            result(op, "Finalize a draft without sending email",
                   "Requires a title, business and customer names, a due date on or after issue, and named items "
                   "with positive quantities. Issuing locks the document. Review delivery options before emailing.",
                   "Document", DOCUMENT)
        else:
            result(op, "Record a document sent outside Joju",
                   "Use after sending the issued document yourself. This action sends no email.",
                   "Document", dict(DOCUMENT, status="sent", delivery_status="sent", version=4))
    elif endpoint == "api.file_document":
        body(op, {"version": VERSION}, {"version": 3}, ["version"])
        action = "delete" if method == "DELETE" else path.split("/")[-1]
        target = {"archive": "archived", "restore": "active", "delete": "trash"}[action]
        result(op, action.title() + " an invoice or quote",
               "Deleting a draft can permanently remove it. Other records move to trash. Restoring does not restart schedules.",
               row(id=ID, filing=enum("active", "archived", "trash", "deleted")), {"id": 142, "filing": target})
    elif endpoint == "api.quote_decision":
        body(op, {"version": VERSION, "decision": DECISION}, {"version": 3, "decision": "accepted"}, ["version", "decision"])
        result(op, "Record a quote decision", "Signed acceptances cannot be changed. Acceptance may prepare an invoice "
               "draft if enabled in automation settings.", "Document",
               dict(DOCUMENT, kind="quote", title="Quote", quote_decision="accepted", quote_stage="accepted", payment_state=None))
    elif endpoint == "api.duplicate":
        body(op, {"kind": KIND}, {"kind": "invoice"}, mandatory=False)
        result(op, "Duplicate a document or convert a quote", "Omit the body to copy the original kind. Converting an "
               "issued quote reuses its linked invoice. Declined quotes cannot be converted.", "Document", DRAFT)
    elif endpoint in ("api.revise", "api.cancel"):
        body(op, {"reason": text(500, True)}, {"reason": "Incorrect quantity"}, ["reason"])
        if endpoint == "api.revise":
            result(op, "Create a correction draft", "Requires an issued document without payments, credits or another correction. "
                   "Issuing the replacement cancels the original.", "Document", dict(DRAFT, id=143, revises_id=142))
        else:
            result(op, "Cancel an issued document", "Provide a reason. Requires a document without payments or credits.",
                   "Document", dict(DOCUMENT, state="cancelled", status="cancelled", payment_state=None))
    elif endpoint == "api.share":
        if method == "POST":
            result(op, "Create a private sharing link", "Revokes previous links. Only for issued documents. "
                   "Share the returned URL only with the intended recipient.", row(url={**TEXT, "format": "uri"}),
                   {"url": public_origin() + "/shared/example-token"})
        else:
            result(op, "Revoke private sharing links", "Revokes all active links for this document.", "Success", {"ok": True})
    elif endpoint == "api.reminders":
        _reminders(op, method)
    elif endpoint == "api.payments":
        params(op, customer_id=ID)
        result(op, "List payments", "Newest booking date first. Reversals are separate entries.", array("Payment"), [PAYMENT])
    elif endpoint == "api.add_payment":
        op["parameters"].append({"in": "header", "name": "Idempotency-Key", "example": "payment-142-1",
                                 "description": "Retry only with the same key, invoice and JSON. Changed data returns 409.",
                                 "schema": {**TEXT, "pattern": "^[A-Za-z0-9_.:-]{1,128}$"}})
        body(op, dict(version=VERSION, amount=MONEY, currency=CURRENCY, date=DATE, method=text(80, True),
                      reference=text(240)), dict(version=3, amount="25.50", currency="CHF", method="Bank transfer"), ["amount"])
        result(op, "Record a payment up to the outstanding balance", "Use a positive amount in the invoice currency. "
               "Date defaults to today and cannot be in the future. Reuse the same Idempotency-Key for a retry.",
               "Document", dict(DOCUMENT, version=4, payments=[PAYMENT], payment_state="partial", status="partial",
                                totals=dict(TOTALS, paid="25.50", balance="214.50")))
    elif endpoint == "api.correct_payment":
        body(op, {"version": VERSION, "reason": text(240, True)}, {"version": 4, "reason": "Duplicate booking"},
             ["version", "reason"])
        result(op, "Reverse a manual payment", "Only for an ID in correctable_payment_ids. The offset is posted today. "
               "The original entry remains in history.", "Document", dict(DOCUMENT, version=5,
               payments=[dict(PAYMENT, reversed=True), dict(PAYMENT, id=2, amount="-25.50", reverses_id=1)]))
    elif endpoint == "api.attachments":
        params(op, version=VERSION)
        if method == "POST":
            body(op, {"file": FILE, "append_to_pdf": {**enum("true", "false"), "default": "true"}},
                 {"file": "timesheet.pdf", "append_to_pdf": "true"}, ["file"], multipart=True)
        elif method == "PATCH":
            body(op, {"version": VERSION, "append_to_pdf": BOOL},
                 {"version": 2, "append_to_pdf": False}, ["version", "append_to_pdf"])
        attachment = dict(id=2, name="timesheet.pdf", url="/api/attachments/2", append_to_pdf=method == "POST", page_count=1)
        result(op, {"POST": "Upload a draft attachment", "PATCH": "Change PDF attachment handling",
                    "DELETE": "Remove a draft attachment"}[method],
               "Editable drafts only. Upload one PDF or image up to 15 MiB and 250 pages. Up to 10 attachments, "
               "40 MiB and 500 pages combined. Set append_to_pdf=false to send a separate file.",
               "Document", dict(DRAFT, attachments=[] if method == "DELETE" else [attachment]))
    elif endpoint == "api.download":
        download(op, "Download a document attachment", "Use the attachment ID from the document.",
                 PDF, "image/jpeg", "image/png")
    elif endpoint == "api.signed_quote":
        params(op, original=enum("1"))
        download(op, "Download a signed quote", "Use original=1 for the unsigned snapshot.", PDF)
    elif endpoint in {"documents.invoice_pdf", "api.reminder_pdf", "documents.customer_statement", "documents.receipt"}:
        params(op, inline=enum("1"))
        if endpoint == "documents.customer_statement":
            params(op, currency=CURRENCY, scope=enum("all", "overdue"), lang=LANG)
            download(op, "Download a customer statement", "Open balances in one currency. Defaults to customer currency.", PDF)
        elif endpoint == "documents.receipt":
            download(op, "Download a payment receipt", "Only unreversed payments can generate receipts.", PDF)
        elif endpoint == "documents.invoice_pdf":
            params(op, version=VERSION)
            download(op, "Download an invoice or quote PDF", "Pass version to reject changes since the last read.", PDF)
        else:
            params(op, for_share=enum("1"))
            download(op, "Download a reminder PDF", "Use for_share=1 to require a current balance and reminder.", PDF)
    else:
        raise ValueError(endpoint)


def _workspace_delivery(op, action, method):
    if action == "send_invoice":
        models = public_models()
        fields = models["CreateInvoice"]["properties"].copy()
        fields.pop("issue")
        item = {**models["LineItem"], "required": [],
                "anyOf": [{"required": ["product_id"]}, {"required": ["name", "price"]}],
                "properties": {**models["LineItem"]["properties"],
                               "product_id": {**ID, "description": "Active product. Explicit line values override defaults."}}}
        fields.update(customer=models["Customer"], customer_id=ID, items=array(item, minItems=1, maxItems=1000),
                      sender={**ADDRESS, "description": "Connected sender. Defaults to the primary mailbox."},
                      recipient={**ADDRESS, "description": "Defaults to customer email. Required if absent."},
                      link={**BOOL, "default": False, "description": "Include a private 30-day link."},
                      **MESSAGE, **COPIES)
        op["parameters"].append(KEY)
        example = dict(customer={"name": "Alpine AG", "email": "accounts@example.test"},
                       items=[{"name": "Consulting", "price": "120.00", "quantity": "2"}], link=False,
                       sender=ADDRESS_SAMPLE, recipient=ATTEMPT["recipient"], cc=["office@example.test"])
        body(op, fields, example, ["items"], oneOf=[{"required": ["customer"]}, {"required": ["customer_id"]}])
        sent = dict(invoice_id=142, number="0142", version=3, delivery=dict(ATTEMPT, cc=example["cc"]),
                    pdf_url="/api/workspace/v1/invoices/142/pdf")
        result(op, "Create, issue and email an invoice using saved contacts and products or custom lines",
               "This grant can send directory data to any recipient in the attached PDF. Choose an active "
               "customer_id or supply a customer. Mix product_id with custom lines. Uses saved customer terms "
               "and currency unless overridden. Check delivery.status even after HTTP 201. Repeating the exact "
               "request and key returns the original invoice and delivery attempt. A changed body returns 409. "
               "After a confirmed failure correct the cause and POST /invoices/{invoice_id}/delivery with the "
               "current version, last_delivery_id and a new key. Do not recreate the invoice. Check the provider "
               "before retrying an unknown result. PDF download and sending again require separate permissions.",
               "InvoiceSendResult", sent, 201)
        op["responses"]["200"] = success("Existing invoice and original email attempt.", "InvoiceSendResult", sent)
    elif action == "bounce":
        sample = ("Original-Envelope-Id: joju-81-replace-with-provider-value\r\n"
                  "Reporting-MTA: dns; mail.example.test\r\n\r\nFinal-Recipient: rfc822; accounts@example.test\r\n"
                  "Action: failed\r\nStatus: 5.1.1\r\n")
        body(op, {"report": text(32768, True)}, {"report": sample}, ["report"])
        result(op, "Record a permanent failure notice from the configured SMTP server",
               "Only for dsn_requested=true. A trusted mailbox integration extracts the RFC 3464 "
               "message/delivery-status part, including Original-Envelope-Id, Reporting-MTA and matching "
               "Final-Recipient, Action: failed and a 5.x.x Status. No MIME headers or attachments. "
               "Read the delivery ID from joju-<id>-<token> in the envelope ID. Duplicate reports are safe.",
               row(id=ID, status=MAIL_STATUS), {"id": 81, "status": "bounced"})
    elif action == "history":
        params(op, limit={**interval(1, 100), "default": 50}, after_id=COUNT)
        attempt = dict(id=17, event_id="evt_" + "a"*32, event_type=TEST, created_at=STAMP,
                       status="delivered", attempts=1, replays=0, last_code=204, delivered_at=STAMP, next_at=None)
        result(op, "List webhook delivery history", "Last 30 days in ascending ID order. Use next_after_id "
               "as after_id until null. Each record tracks the latest delivery cycle and total manual replays.",
               "WebhookHistory", {"items": [attempt], "next_after_id": None})
    elif method == "GET":
        multiple = action == "hooks"
        result(op, "List webhooks" if multiple else "Read a webhook",
               "Shows the host, subscription list and activation state. Destination paths and secrets remain private.",
               array("Webhook") if multiple else "Webhook", [HOOK] if multiple else HOOK)
    else:
        action = {"DELETE": "delete", "PATCH": "events"}.get(method, action)
        version = {"version": VERSION}
        sample = {"version": 1}
        if action == "hooks":
            version, sample = {"url": {**text(2048, True), "format": "uri", "pattern": "^https://"}}, {
                "url": "https://hooks.example.test/joju"}
        if action in {"hooks", "events"}:
            version["events"], sample["events"] = SUBSCRIPTIONS, HOOK["events"]
        body(op, version, sample, list(version))
        if action == "delete":
            result(op, "Delete a webhook", "Removes this endpoint, queued deliveries and history.", code=204)
            return
        title, description = {
            "hooks": ("Register a webhook", "Up to 10 unique public HTTPS endpoints on port 443, reachable via IPv4. "
                      "Store the one-time secret and send a test. A 2xx response activates the endpoint."),
            "events": ("Replace webhook subscriptions", "Removed events stop pending deliveries."),
            "test": ("Queue a signed webhook test", "Refresh the endpoint after delivery to get its current version."),
            "rotate": ("Rotate the webhook secret", "Replace the old secret immediately and send a new test."),
            "replay": ("Replay a webhook delivery", "Requeue a delivered or failed event within 30 days at "
                       "its original subscribed endpoint. Same event ID and payload, fresh timestamp and signature. "
                       "Reload the endpoint version before requesting another replay."),
        }[action]
        example = dict(HOOK, version=1 if action in ("hooks", "test") else 2)
        if action in {"rotate", "hooks"}:
            example["secret"] = "whsec_" + "A"*43 + "="
        result(op, title, description, "WebhookSecret" if "secret" in example else "Webhook",
               example, 201 if action == "hooks" else 200)


def _reminders(op, method):
    defaults = [{"level": i, "title": f"Reminder {i}", "body": "Please settle the balance.", "due_date": DAY_2}
                for i in (1, 2, 3)]
    sample = dict(history=[], defaults=defaults, today=DAY_1, balance="240.00", fees="0.00", next_level=1, version=4,
                  currency="CHF")
    if method == "GET":
        result(op, "List payment reminders", "Read next_level before creating a reminder. "
               "It is null when none is available.", "ReminderList", sample)
    else:
        body(op, {"version": VERSION, "level": LEVEL, "fee": {**MONEY, "description": "Up to 999999.99."},
                  "body": text(1600, True), "due_date": DATE}, {"version": 4, "level": 1}, ["version", "level"])
        first = dict(defaults[0], id=1, issued_on=DAY_1, created_at=STAMP, fee="0.00", previous_fees="0.00",
                     received="0.00", balance="240.00", currency="CHF", number="0142", pdf_url="/api/invoices/142/reminders/1/pdf")
        result(op, "Issue the next payment reminder without emailing it",
               "Only for an unpaid issued invoice. Due date must be today or later. Creating one manually stops "
               "automatic reminders. To email it use the returned version and last history entry's id as reminder_id.",
               "ReminderList", dict(sample, history=[first], next_level=2, version=5), 201)


def _email(op, endpoint, method):
    if endpoint == "api.email_senders":
        _result(op, "List connected company senders",
                "Only these addresses can send mail. If disconnected, download an email draft or ask an "
                "administrator to connect a mailbox in Joju.", "CompanySenders")
    elif endpoint == "api.email_deliveries":
        params(op, invoice_id=ID, status=MAIL_STATUS, after_id={"type": "integer", "minimum": 0},
               limit={"type": "integer", "minimum": 1, "maximum": 100, "default": 50})
        _result(op, "List invoice, quote and reminder email attempts",
                "Results are ordered by increasing delivery ID. Keep filters unchanged and pass next_after_id "
                "as after_id until null. Payslip history is separate.", "DeliveryPage")
    elif endpoint == "api.deliver" and method == "GET":
        params(op, reminder_id=ID)
        _result(op, "Read suggested email text, addresses and recent attempts",
                "Requires an active issued document and a connected mailbox. For a reminder, pass its ID. "
                "An empty recipient requires an address in the next request. Nothing is sent.", "DeliveryOptions")
    elif endpoint in {"api.deliver", "api.delivery_preview"}:
        schema = _input(["version"], {
            "version": VERSION, "last_delivery_id": LAST, **MESSAGE, **COPIES,
            "sender": {**ADDRESS, "description": "One address from GET /email/senders. Defaults to default_sender."},
            "recipient": {**ADDRESS, "description": "One address for this message only. Defaults to the document "
                          "email and is required when that address is missing. Scheduled reminders are unchanged."},
            "reminder_id": {**ID, "description": "ID of the current reminder, not its level. Omit for invoice or quote."},
            "link": {"type": "boolean", "description": "Include a private viewing link. Defaults to true for invoices "
                     "and quotes. Omit or set false for reminders."},
        })
        schema.update({"if": {"required": ["reminder_id"]}, "then": {"properties": {"link": {"const": False}}}})
        _body(op, schema, {"version": 3, "last_delivery_id": 0, "sender": "billing@example.test",
                           "recipient": "accounts@example.test", "link": False,
                           "subject": "Invoice 1042", "body": "Hello,\n\nPlease find invoice 1042 attached. Thank you."})
        if endpoint == "api.delivery_preview":
            _result(op, "Preview an email and its attachments",
                    "Validate the proposed send and render the PDF without generating a link, contacting SMTP "
                    "or changing delivery status. Review addresses and files, then submit the same request body "
                    "to POST /invoices/{invoice_id}/delivery with an Idempotency-Key.", "DeliveryPreview")
        else:
            op["parameters"].append(KEY)
            _result(op, "Send an issued invoice, quote or current reminder by email",
                    "Sends immediately from the connected mailbox. The PDF and applicable attachments are included "
                    "automatically (17 MiB combined). Check status even on HTTP 200. A reused key with changed "
                    "data returns 409. Read the current version again after sending.", "Delivery")
    elif endpoint in {"api.email_draft", "api.reminder_draft"}:
        label = "reminder" if endpoint == "api.reminder_draft" else "invoice or quote"
        _body(op, _input(["version"], {"version": VERSION, "email": ADDRESS, **MESSAGE}),
              {"version": 3, "email": "accounts@example.test"})
        _result(op, f"Download an unsent {label} email with PDF",
                "Open the .eml file in a mail client. Omit email to leave To blank. No SMTP connection, "
                "private link or delivery record is created.", "message/rfc822")
    elif endpoint == "api.followup":
        _body(op, _input(["version", "days"], {
            "version": VERSION, "days": {"type": "integer", "minimum": 0, "maximum": 365},
            "last_level": {**LEVEL, "default": 1},
        }), {"version": 4, "days": 7, "last_level": 2})
        _result(op, "Schedule or stop automatic reminders",
                "For a sent unpaid invoice, set days after each deadline and the final reminder level. "
                "Uses the primary mailbox and saved document address. Set days to 0 to stop.", "Followup")
    elif endpoint == "payroll.pay_delivery":
        if method == "GET":
            _result(op, "Check payslip recipient and delivery history",
                    "Confirm the saved employee address and last_id before sending.", "PayslipOptions")
        else:
            op["parameters"].append(KEY)
            _body(op, _input(["confirm", "last_id"], {"confirm": ADDRESS, "last_id": LAST}),
                  {"confirm": "employee@example.test", "last_id": 0})
            _result(op, "Email a payslip to its employee",
                    "Use the exact recipient from GET as confirm. This address cannot be overridden. "
                    "Check status even on HTTP 200.", "PayslipResult")
