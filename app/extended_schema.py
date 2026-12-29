"""Public API contracts for document actions, receipts, expenses, reports, payroll and CAMT."""
from .expenses import COSTS, MONTHS
from .finance import PRECISIONS
from .public_api_schema import _input, _json, _ref
from .salary import ADDITION_KINDS, PAY_TYPES, STANDARD

ID = {"type": "integer", "minimum": 1, "maximum": 2147483647}
TEXT = {"type": "string"}
BOOLEAN = {"type": "boolean"}
DAY = {"type": "string", "format": "date"}
TIME = {"type": "string", "format": "date-time"}
CURRENCY = {"type": "string", "enum": list(PRECISIONS)}
AMOUNT = {"type": "string", "pattern": r"^[0-9]{1,15}(\.[0-9]{1,3})?$",
          "description": "Decimal string in the selected currency, including its precision."}
FILE = {"type": "string", "format": "binary"}
PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SCOPES = {
    "expensesKey": "Expenses key. Read expenses and register one-off or recurring costs.",
    "reportsKey": "Business reports key. Export sales and expenses, excluding payroll and receipt files.",
    "payrollKey": "Confidential payslip key for every employee of a Swiss business.",
    "bankKey": "Bank reconciliation key. Includes invoice balances, payments and reversals across the company.",
    "receiptUploadKey": "Receipt upload key. Submit files for review without access to existing documents.",
}


def _records(properties, *required):
    return {"type": "object", "properties": properties, "required": list(required) or list(properties)}


def _list(name):
    return {"type": "array", "items": _ref(name)}


def _query(name, schema, required=True):
    return {"name": name, "in": "query", "required": required, "schema": schema}


def _add(spec, method, path, operation, title, description, response, *, scope="invoiceKey",
         params=(), body=None, multipart=False, idempotent=False, created=False):
    """Keep authorization, parameters and retry behavior visible to code generators."""
    parameters = [{"name": name, "in": "path", "required": True, "schema": ID}
                  for name in ("id", "reminder_id") if "{" + name + "}" in path]
    parameters.extend(params)
    if idempotent:
        parameters.append({
            "name": "Idempotency-Key", "in": "header", "required": True,
            "description": "Use one unique value per action. Retry only with the same connection and body.",
            "schema": {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{1,128}$"},
        })
    errors = {
        "400": "Malformed request.", "401": "Missing, invalid, expired or revoked key.",
        "403": "Check the key scope, permissions, company pause state and transaction limit.",
        "404": "Record unavailable to this key.", "409": "Refresh the record or check for prior success.",
        "422": "Invalid fields or settings.", "429": "Rate limited. Wait before retrying.",
    }
    if body:
        errors.update({"413": "Request too large.", "415": "Incorrect request media type."})
    responses = {status: _json(message, "Error") for status, message in errors.items()}
    if response in (PDF, XLSX):
        responses["200"] = {"description": "Private document.", "content": {response: {"schema": FILE}}}
    elif response == "BankHistory":
        responses["200"] = {"description": title, "content": {"application/json": {"schema": _list("BankImport")}}}
    else:
        responses["200"] = _json("Previously processed request." if created else title, response)
        if created:
            responses["201"] = _json(title, response)
    op = {"operationId": operation, "summary": title, "description": description, "security": [{scope: []}],
          "responses": responses, "parameters": parameters}
    if body:
        content = "multipart/form-data" if multipart else "application/json"
        op["requestBody"] = {"required": True, "content": {content: {"schema": _ref(body)}}}
    spec["paths"].setdefault("/api/v1/" + path, {})[method] = op


def _documents(spec):
    schemas = spec["components"]["schemas"]
    base = "invoices/{id}"
    schemas["InvoiceVersion"] = _input(["version"], {"version": ID})
    for method, path, name, summary in (
        ("post", "/archive", "archiveInvoice", "Archive an active invoice"),
        ("delete", "", "trashInvoice", "Move an invoice to trash and revoke its public link"),
        ("post", "/restore", "restoreInvoice", "Restore an invoice without reactivating old links"),
    ):
        _add(spec, method, base + path, name, summary,
             "Requires filing access on the creating connection. Supply the latest invoice version in JSON, "
             "including for DELETE. Check the invoice before retrying. No payment is removed.",
             "Invoice", body="InvoiceVersion")
    default = {"level": {"type": "integer", "minimum": 1, "maximum": 3}, "title": TEXT, "body": TEXT, "due_date": DAY}
    schemas["ReminderDefault"] = _records(default)
    schemas["Reminder"] = _records({
        **default, "id": ID, "issued_on": DAY, "created_at": TIME, "fee": TEXT, "previous_fees": TEXT,
        "received": TEXT, "balance": TEXT, "currency": CURRENCY, "number": TEXT, "pdf_url": TEXT,
    })
    schemas["ReminderHistory"] = _records({
        "history": _list("Reminder"), "defaults": _list("ReminderDefault"), "today": DAY,
        "balance": TEXT, "fees": TEXT, "version": ID, "currency": CURRENCY,
        "next_level": {"type": ["integer", "null"], "minimum": 1, "maximum": 3},
    })
    schemas["CreateReminder"] = _input(["level"], {
        "level": default["level"], "version": ID, "body": {"type": "string", "minLength": 1, "maxLength": 1600},
        "due_date": DAY, "fee": {**AMOUNT, "default": "0", "description": "New fee only, up to 999999.99."},
    })
    _add(spec, "get", base + "/reminders", "listReminders", "Review payment reminders",
         "Check the balance, next level and prior deadlines. A null next_level means no letter is available.",
         "ReminderHistory")
    _add(spec, "post", base + "/reminders", "createReminder", "Save a payment reminder and apply its fee",
         "Requires issuing permission. Check current payments and deadlines first. Supply the latest version "
         "to reject stale changes. Saves a real letter and charges any fee. Does not email the customer.",
         "Reminder", body="CreateReminder", idempotent=True, created=True)
    _add(spec, "get", base + "/reminders/{reminder_id}/pdf", "downloadReminderPdf", "Download a saved reminder",
         "Uses the original balance. Set for_share to 1 to reject outdated letters.", PDF,
         params=[_query("for_share", {"type": "string", "enum": ["1"]}, False)])


def _expenses(spec):
    schemas = spec["components"]["schemas"]
    fields = {
        "label": {"type": "string", "minLength": 1, "maxLength": 160}, "supplier": {**TEXT, "maxLength": 160},
        "currency": CURRENCY, "amount": {**AMOUNT, "description": "Positive total including VAT."},
        "vat": {**AMOUNT, "description": "VAT amount up to the total. Omit if unknown."},
        "start_date": DAY, "end_date": {**DAY, "description": "Last included date for recurring expenses."},
        "frequency": {"type": "string", "enum": list(MONTHS), "default": "once"},
        "category": {"type": "string", "enum": list(COSTS), "default": "other"}, "note": {**TEXT, "maxLength": 1000},
    }
    schemas["CreateExpense"] = _input(["label", "currency", "amount", "start_date"], fields)
    schemas["ExpenseId"] = _records({"id": ID})
    schemas["ExpenseOccurrence"] = _records({
        **fields, "id": ID, "version": ID, "day": DAY, "vat": TEXT, "end_date": TEXT,
        "receipt_id": {"type": "null"},
    })
    schemas["MonthlyExpenses"] = _records({
        "start": DAY, "end": DAY, "currency": CURRENCY, "total": TEXT, "rows": _list("ExpenseOccurrence"),
    })
    _add(spec, "get", "expenses", "listExpenses", "List expenses by month and currency",
         "Includes recurring occurrences and manual entries. Excludes payroll and receipt links.",
         "MonthlyExpenses", scope="expensesKey", params=[
             _query("month", {"type": "string", "pattern": r"^[1-9]\d{3}-(0[1-9]|1[0-2])$"}), _query("currency", CURRENCY),
         ])
    _add(spec, "post", "expenses", "createExpense", "Record an expense or recurring schedule",
         "Creates an actual expense. Recurring limits apply to each occurrence. Manage receipts in Joju.",
         "ExpenseId", scope="expensesKey", body="CreateExpense", idempotent=True, created=True)
    schemas["ReceiptUpload"] = _input(["file"], {"file": {
        **FILE, "description": "One PDF (up to 12 pages), JPEG, PNG, HEIC or WebP, up to 12 MiB and 32 megapixels.",
    }})
    schemas["ReceiptResult"] = _records({"duplicate": BOOLEAN, "review_required": BOOLEAN}, "duplicate")
    _add(spec, "post", "receipts", "uploadReceipt", "Upload a receipt for review",
         "Send one multipart file. No expense is posted. Local recognition only. A repeated file returns 200 "
         "and duplicate true without exposing existing receipt details.",
         "ReceiptResult", scope="receiptUploadKey", body="ReceiptUpload", multipart=True, created=True)
    for suffix, mime in (("pdf", PDF), ("xlsx", XLSX)):
        _add(spec, "get", "reports/business." + suffix, "downloadBusinessReport" + suffix.title(),
             "Export a business report in " + suffix.upper(),
             "Inclusive period up to 3,660 days and one currency. Excludes payroll and receipt files. "
             "Future dates may include projected recurring costs.", mime, scope="reportsKey",
             params=[_query("start", DAY), _query("end", DAY), _query("currency", CURRENCY)])


def _payroll(spec):
    schemas = spec["components"]["schemas"]
    chf = {"type": ["string", "integer"], "minimum": 0, "maximum": 9999999,
           "pattern": r"^[0-9]{1,7}(\.[0-9]{1,2})?$"}
    percent = {"type": ["string", "integer"], "minimum": 0, "maximum": 100,
               "pattern": r"^([0-9]{1,2}(\.[0-9]{1,3})?|100(\.0{1,3})?)$"}
    rule = _input(["kind", "value"], {
        "code": {"type": "string", "enum": [*STANDARD, "custom"], "default": "custom"},
        "label": {"type": "string", "minLength": 1, "maxLength": 80},
        "kind": {"type": "string", "enum": ["fixed", "percent"]}, "value": {"type": ["string", "integer"]},
    })
    rule["allOf"] = [
        {"if": {"properties": {"kind": {"const": "fixed"}}}, "then": {"properties": {"value": chf}},
         "else": {"properties": {"value": percent}}},
        {"if": {"properties": {"code": {"const": "custom"}}}, "then": {"required": ["label"]}},
    ]
    schemas["Deduction"] = rule
    schemas["PayslipAddition"] = _input(["label", "kind", "amount"], {
        "label": {"type": "string", "minLength": 1, "maxLength": 80},
        "kind": {"type": "string", "enum": list(ADDITION_KINDS),
                 "description": "supplement increases gross pay and the contribution base, allowance increases "
                                "gross pay only, expense is reimbursed after deductions."},
        "amount": {**chf, "minimum": 1, "not": {"type": "string", "pattern": r"^0+(\.0+)?$"}},
    })
    schemas["PayslipRequest"] = _input(["employee_id", "start", "end"], {
        "employee_id": ID, "version": ID, "start": DAY, "end": DAY, "pay_type": {"type": "string", "enum": list(PAY_TYPES)},
        "salary": chf, "hourly_rate": chf, "hours": {**chf, "maximum": 99999, "pattern": r"^[0-9]{1,5}(\.[0-9]{1,2})?$"},
        "supplement": chf, "allowances": chf, "reimbursement": chf, "bonus": chf, "thirteenth": BOOLEAN,
        "holiday_rate": percent, "vacation_rate": percent, "note": {**TEXT, "maxLength": 600},
        "additions": {**_list("PayslipAddition"), "maxItems": 30,
                      "description": "Replaces the saved named pay items. Use [] to omit them for this PDF."},
        "deductions": {**_list("Deduction"), "maxItems": 30,
                       "description": "Replaces all saved deductions for this PDF. Use each standard code only once."},
    })
    _add(spec, "post", "payroll/payslip.pdf", "generatePayslipPdf", "Generate a confidential payslip PDF",
         "Swiss businesses only. Use an internal employee ID. Omitted pay details use saved settings. "
         "No automatic proration. Logs the download without saving a payslip, posting costs or sending mail.",
         PDF, scope="payrollKey", body="PayslipRequest")


def _bank(spec):
    schemas = spec["components"]["schemas"]
    form = {
        "file": {**FILE, "description": "CAMT.053 or CAMT.054 XML file, .xml extension, up to 5 MiB."},
        "choices": {**TEXT, "description": "JSON object keyed by row index. false skips a row, true accepts "
                    "an overpayment up to the balance, an invoice ID assigns a row. Preview again after changes.",
                    "example": '{"0":false,"1":42}'},
    }
    schemas["BankPreviewForm"] = _input(["file"], form)
    schemas["BankConfirmationForm"] = _input(["file", "token"], {**form, "token": {**TEXT, "maxLength": 512}})
    count = {"type": "integer", "minimum": 0}
    optional_id = {"type": ["integer", "null"]}
    schemas["BankRow"] = _records({
        "index": count, "date": DAY, "currency": CURRENCY, "reversal": BOOLEAN, "selected": BOOLEAN,
        "invoice_id": optional_id, "suggested_id": optional_id, "number": TEXT, "customer": TEXT, "payer": TEXT,
        "description": TEXT, "reference": TEXT, "amount": TEXT, "balance": TEXT, "applied": TEXT,
        "remaining": TEXT, "excess": TEXT, "status": {"type": "string", "enum": [
            "matched", "partial", "overpaid", "unmatched", "ambiguous", "paid", "before_issue", "currency_mismatch",
            "possible_duplicate", "duplicate", "future", "unmatched_reversal", "reversal", "skipped",
        ]},
    })
    schemas["BankInvoice"] = _records({"id": ID, "number": TEXT, "customer": TEXT, "currency": CURRENCY, "balance": TEXT})
    common = {"kind": TEXT, "account": TEXT, "currency": CURRENCY, "skipped": count}
    schemas["BankPreview"] = _records({**common, "rows": _list("BankRow"), "token": TEXT,
                                        "invoices": _list("BankInvoice")})
    record = {**common, "id": ID, "count": count, "applied_count": count, "created_at": TIME}
    schemas["BankImport"] = _records(record)
    schemas["BankDetails"] = _records({**record, "rows": _list("BankRow")})
    _add(spec, "post", "bank-imports/preview", "previewBankImport", "Review bank matches before posting",
         "Checks the account, currency, references and duplicate payments. One account and currency, up to "
         "2,000 eligible transactions. Review every selected row. This action does not register payments.",
         "BankPreview", scope="bankKey", body="BankPreviewForm", multipart=True)
    _add(spec, "post", "bank-imports/confirm", "confirmBankImport", "Post reviewed payments and reversals",
         "Records real payments. Require human approval. Submit the identical file, choices and preview token within "
         "15 minutes. Retry unchanged. On 409 check prior imports and obtain a fresh preview.",
         "BankDetails", scope="bankKey", body="BankConfirmationForm", multipart=True, created=True)
    _add(spec, "get", "bank-imports", "listBankImports", "List recent bank imports",
         "Most recent 50 first. Pass the last ID as before for the next page.",
         "BankHistory", scope="bankKey", params=[_query("before", ID, False)])
    _add(spec, "get", "bank-imports/{id}", "getBankImport", "Read a confirmed bank import",
         "Includes the recorded decisions. Payer names and bank descriptions are removed.", "BankDetails", scope="bankKey")


def extend(spec):
    spec["components"]["securitySchemes"].update({
        key: {"type": "http", "scheme": "bearer", "description": description} for key, description in SCOPES.items()
    })
    _documents(spec)
    _expenses(spec)
    _payroll(spec)
    _bank(spec)
