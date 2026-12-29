"""Wire examples for the scoped REST API, with no live data or credentials."""

DAY = "2027-04-01"
END = "2027-04-30"
STAMP = "2027-04-01T08:30:00Z"
BUYER = {"name": "Example Studio", "country": "CH", "email": "buyer@example.test"}
LINE = {"name": "Design", "price": "120", "quantity": "2", "unit": "h", "tax": "8.1"}
TOTALS = {"subtotal": "240.00", "discount": "0.00", "shipping": "0.00", "tax": "19.44",
          "total": "259.44", "paid": "0.00", "balance": "259.44", "lines": ["240.00"],
          "taxes": [{"rate": "8.1", "amount": "19.44"}]}
DOC = {"customer": BUYER, "items": [LINE], "currency": "CHF", "issue_date": DAY, "terms": 29}
SAVED = {**DOC, "id": 42, "version": 2, "number": "0042", "state": "draft", "status": "draft",
         "filing": "active", "due_date": END, "totals": TOTALS, "payment_state": None,
         "reminder_count": 0, "is_overdue": False, "payment_reference": None,
         "pdf_url": "/api/v1/invoices/42/pdf", "reminders_url": "/api/v1/invoices/42/reminders"}
LETTER = {"level": 1, "title": "First reminder", "body": "Please settle the outstanding balance.", "due_date": END}
COST = {"label": "Office rent", "start_date": DAY, "amount": "750.00", "currency": "CHF", "frequency": "monthly"}
STATEMENT = {"kind": "camt.053", "account": "CH…8901", "currency": "CHF", "skipped": 0}
IMPORT = {**STATEMENT, "id": 7, "count": 1, "applied_count": 1, "created_at": STAMP}
MATCH = {"index": 0, "date": DAY, "currency": "CHF", "reversal": False, "selected": True,
         "invoice_id": 42, "suggested_id": 42, "number": "0042", "customer": BUYER["name"],
         "payer": "", "description": "", "reference": "0042", "amount": "259.44", "balance": "259.44",
         "applied": "259.44", "remaining": "0.00", "excess": "0.00", "status": "matched"}
PENDING = {"id": 9, "action": "invoice", "state": "pending", "result_id": None}
REQUESTS = {
    "CreateInvoice": {**DOC, "issue": False},
    "ProposalInput": {"action": "invoice", "data": DOC},
    "CreateReminder": {"version": 3, "level": 1, "fee": "0.00"},
    "InvoiceVersion": {"version": 3},
    "CreateExpense": COST,
    "PayslipRequest": {"employee_id": 8, "start": DAY, "end": END},
    "ReceiptUpload": {"file": "receipt.pdf"},
    "BankPreviewForm": {"file": "statement.xml"},
    "BankConfirmationForm": {"file": "statement.xml", "token": "REPLACE_WITH_PREVIEW_TOKEN"},
}
RESULTS = {
    "getInvoice": SAVED, "createInvoice": SAVED,
    "archiveInvoice": {**SAVED, "filing": "archived", "version": 4},
    "trashInvoice": {**SAVED, "filing": "trash", "version": 4},
    "restoreInvoice": {**SAVED, "version": 4},
    "listReminders": {"history": [], "defaults": [LETTER], "today": DAY, "balance": "259.44", "fees": "0.00",
                      "version": 3, "currency": "CHF", "next_level": 1},
    "createReminder": {**LETTER, "id": 5, "issued_on": DAY, "created_at": STAMP, "fee": "0.00",
                       "previous_fees": "0.00", "received": "0.00", "balance": "259.44", "currency": "CHF",
                       "number": "0042", "pdf_url": "/api/v1/invoices/42/reminders/5/pdf"},
    "createExpense": {"id": 24},
    "listExpenses": {"start": DAY, "end": END, "currency": "CHF", "total": "750.00",
                     "rows": [{**COST, "id": 24, "category": "other", "supplier": "Alpine AG",
                               "vat": "", "note": "", "version": 1, "day": DAY, "end_date": "", "receipt_id": None}]},
    "uploadReceipt": {"duplicate": False, "review_required": True},
    "listBankImports": [IMPORT], "getBankImport": {**IMPORT, "rows": [MATCH]},
    "confirmBankImport": {**IMPORT, "rows": [MATCH]},
    "previewBankImport": {**STATEMENT, "rows": [MATCH], "token": "REPLACE_WITH_PREVIEW_TOKEN",
                          "invoices": [{"id": 42, "customer": BUYER["name"], "number": "0042",
                                        "currency": "CHF", "balance": "259.44"}]},
    "assistantPermissions": {"permissions": ["invoices", "invoice_drafts"], "max_amount": None,
                             "currency": None, "review_required": True},
    "searchBusinessRecords": {"items": [{"id": 42, "kind": "invoice", "number": "0042", "customer": {"name": BUYER["name"]},
                                        "status": "issued", "currency": "CHF", "state": "issued", "version": 3,
                                        "issue_date": DAY, "due_date": END, "totals": {"balance": "259.44"}}],
                              "next": None, "as_of": DAY},
    "previewProposal": {"action": "invoice", "saved": False,
                        "preview": {**DOC, "language": "en", "notes": "", "reference": "", "due_date": END,
                                    "totals": TOTALS, "tax_inclusive": False}},
    "proposeForApproval": PENDING, "checkProposal": PENDING,
}
PARAMETERS = {"month": "2027-04", "start": DAY, "end": END, "currency": "CHF", "resource": "invoices",
              "id": 42, "reminder_id": 5, "status": "issued", "filing": "active", "q": "Example", "limit": 25,
              "after": 0, "before": 23, "for_share": "1", "project_id": 8, "unbilled": True,
              "Idempotency-Key": "order-2048"}


def examples(spec):
    for methods in spec["paths"].values():
        for op in methods.values():
            name = op["operationId"]
            for p in op.get("parameters", []):
                if p["name"] in PARAMETERS:
                    p["example"] = PARAMETERS[p["name"]]
            for media in op.get("requestBody", {}).get("content", {}).values():
                ref = media["schema"]["$ref"].rsplit("/", 1)[-1]
                media.setdefault("example", REQUESTS[ref])
            for code, response in op["responses"].items():
                for mime, media in response.get("content", {}).items():
                    if not code.startswith("2"):
                        media["example"] = {"error": response["description"]}
                    elif mime != "application/json":
                        media["example"] = "%PDF-1.7 …" if mime == "application/pdf" else "PK …"
                    elif name == "uploadReceipt" and code == "200":
                        media["example"] = {"duplicate": True}
                    else:
                        media["example"] = RESULTS[name]
