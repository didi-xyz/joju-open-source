"""Workspace contracts for expenses, receipts, projects, timers and reporting."""
from .expenses import COSTS, MONTHS
from .receipts import CATEGORIES
from .workspace_catalog_schema import DECIMAL, PERCENT, TAXES
from .workspace_contract import (
    BOOL, COUNT, CURRENCY, DAY, DAY_1, DAY_2, FILE, ID, MONEY, MONTH, PDF, TEXT, VERSION, XLSX, ZIP,
    array, body, download, enum, extra, interval, optional, params, result, row, success, text,
)

EMPTY_DAY = {"anyOf": [DAY, {"const": ""}]}
COST = enum(*COSTS)
FREQUENCY = enum(*MONTHS)
EXPENSE = dict(id=23, version=1, day=DAY_1, label="Office rent", supplier="Property AG",
               category="premises", amount="900", currency="CHF", vat="", start_date=DAY_1, end_date="",
               frequency="monthly", receipt_id=None, note="")
SCAN = dict(id=7, version=1, filename="cafe.pdf", pages=1, merchant="Café", day=DAY_1, period="2027-04",
            category="other", source="manual", note="", amount="22.50", vat="", currency="CHF",
            archived=False, pdf=True, has_expense=False, uploader="Alex")
EVIDENCE = dict(id=7, version=1, supplier="Café", filename="cafe.pdf", category="other", start_date=DAY_1,
                period="2027-04", amount="22.50", currency="CHF", vat="", can_file=True)
PROJECT = dict(id=3, name="Shop redesign", customer="Alpine AG", budget_minutes=600, status="active", version=1, seconds=3600)
ENTRY = dict(id=9, project_id=3, project=PROJECT["name"], day=DAY_1, seconds=3600, description="Design",
             billable=True, version=1, editable=True, user_id=5, employee="Alex", invoice_id=None, reassignable=True)
PERSON = row(id=ID, name=TEXT)
STATUS = enum("active", "paused", "completed")
SEARCH = {**text(120), "example": "Café"}
FOLDER = {**TEXT, "pattern": r"^(all|archive|unfiled|[1-9]\d{3}(-(0[1-9]|1[0-2]))?)$", "default": "all",
          "description": "Active, archived or unfiled receipts, a year or a month."}


def schemas():
    return {
        "Expense": extra(row(id=ID, version=VERSION, day=DAY, label=TEXT, supplier=TEXT, category=COST, amount=TEXT,
                             currency=CURRENCY, vat=TEXT, start_date=DAY, end_date=EMPTY_DAY, frequency=FREQUENCY,
                             receipt_id=optional(ID), note=TEXT), has_receipt=BOOL),
        "ReceiptChoice": row(id=ID, version=VERSION, supplier=TEXT, filename=TEXT, category=TEXT, start_date=EMPTY_DAY,
                             period=optional(TEXT), amount=TEXT, currency=TEXT, vat=TEXT, can_file=BOOL),
        "Receipt": extra(row(id=ID, version=VERSION, filename=TEXT, pages=ID, merchant=TEXT, day=EMPTY_DAY,
                             period=TEXT, category=TEXT, source=TEXT, note=TEXT, amount=TEXT, vat=TEXT, currency=TEXT,
                             archived=BOOL, pdf=BOOL), has_expense=BOOL, uploader=optional(TEXT), can_delete=BOOL),
        "Project": extra(row(id=ID, name=TEXT, status=STATUS), customer=TEXT, budget_minutes=optional(ID),
                         version=VERSION, seconds=COUNT),
        "TimeEntry": extra(row(id=ID, project_id=ID, project=TEXT, day=DAY, seconds=optional(COUNT), description=TEXT,
                               billable=BOOL, version=VERSION, editable=BOOL),
                           user_id=ID, employee=TEXT, invoice_id=optional(ID), reassignable=BOOL, elapsed=COUNT),
    }


def expenses(op, endpoint, method):
    if endpoint == "listing":
        params(op, month=MONTH, currency=CURRENCY)
        result(op, "Read monthly expenses", "Defaults to the current month and company currency. CHF totals may "
               "include payroll when authorized. Use day and version to change a particular occurrence.",
               extra(row(rows=array("Expense"), start=DAY, end=DAY, currency=CURRENCY, total=TEXT), payroll=TEXT),
               dict(rows=[dict(EXPENSE, has_receipt=False)], start=DAY_1, end=DAY_2, currency="CHF", total="900"))
    elif endpoint == "schedules":
        params(op, required=["currency"], currency=CURRENCY, month=MONTH)
        result(op, "List recurring expenses", "Returns the next occurrence on or after the selected month.",
               array("Expense"), [EXPENSE])
    elif endpoint == "receipt_choices":
        params(op, q=SEARCH, page=ID)
        result(op, "Find unbooked receipts", "Search by merchant or filename. Read up to 25 records per page.",
               row(rows=array("ReceiptChoice"), more=BOOL), dict(rows=[EVIDENCE], more=False))
    elif endpoint == "change" and method == "DELETE":
        body(op, {"version": VERSION, "day": DAY}, {"version": 1, "day": DAY_1}, ["version", "day"])
        result(op, "Stop an expense from a selected date",
               "Use day from the monthly listing. Stops this and future occurrences and retains earlier bookings.",
               row(removed=BOOL), {"removed": True})
    else:
        create = method == "POST"
        values = dict(label=text(160, True), supplier=text(160), category=COST, amount=MONEY, currency=CURRENCY,
                      vat=optional({"anyOf": [MONEY, {"const": ""}]}), frequency=FREQUENCY, note=text(1000),
                      start_date=DAY, end_date=optional(EMPTY_DAY), receipt_id=ID, receipt_version=VERSION,
                      file_receipt={**BOOL, "description": "Also file your own newly uploaded, unedited receipt."})
        required = ["label", "amount", "start_date"]
        example = dict(label="Office rent", category="premises", amount="900", currency="CHF",
                       frequency="monthly", start_date=DAY_1)
        if not create:
            values.update(version=VERSION, day=DAY, receipt_for_day=BOOL)
            required.extend(["version", "day"])
            example.update(version=1, day=DAY_1)
        body(op, values, example, required, dependentRequired={"receipt_id": ["receipt_version"]})
        result(op, "Create an expense" if create else "Replace an expense from one occurrence",
               "Use a positive gross amount. VAT cannot exceed it. End dates are only for schedules. "
               "Link one receipt by ID and version to a one-off booking." + ("" if create else
               " Use day from the listing. For a recurring expense start_date must equal day. "
               "Set receipt_for_day=true with the unchanged frequency and end date to book just this receipt."),
               "Expense", EXPENSE, 201 if create else 200)


def receipts(op, endpoint, path):
    if endpoint in ("original", "receipt_upload", "upload"):
        if endpoint == "original":
            download(op, "Download a receipt original", "Retrieve the unmodified upload by receipt ID.",
                     "application/octet-stream")
            return
        expense = endpoint == "receipt_upload"
        body(op, {"file": FILE}, {"file": "cafe.pdf"}, ["file"], multipart=True)
        model = "ReceiptChoice" if expense else "Receipt"
        example = dict(duplicate=False, receipt=EVIDENCE if expense else SCAN)
        schema = row(duplicate=BOOL, receipt={"$ref": "#/components/schemas/" + model})
        if not expense:
            schema, example = extra(schema, fallback=BOOL), dict(example, fallback=False)
        result(op, "Upload evidence for an expense" if expense else "Upload and scan a receipt",
               "Submit a PDF, PNG, JPEG, WebP or HEIC file up to 12 MiB. A duplicate returns 200." +
               (" Book separately with receipt_id and receipt_version." if expense else
                " Inspect the proposed merchant, date, amount and currency before filing."), schema, example, 201)
        op["responses"]["200"] = success("Duplicate upload.", extra(row(duplicate=BOOL), receipt=schema["properties"]["receipt"]),
                                        dict(duplicate=True, receipt=example["receipt"]))
    elif endpoint == "listing":
        params(op, folder=FOLDER, q=SEARCH, page=ID, uploaded_by=ID)
        result(op, "Browse receipts", "Up to 30 results per page, newest first. Search merchant, filename or note.",
               extra(row(counts={"type": "object", "additionalProperties": COUNT}, page=ID, pages=ID, total=COUNT,
                         rows=array("Receipt")), uploaders=array(PERSON)),
               dict(counts={"all": 1, "unfiled": 0, "archive": 0, "2027": 1, "2027-04": 1},
                    page=1, pages=1, total=1, rows=[SCAN], uploaders=[]))
    elif endpoint == "preview":
        params(op, page=ID)
        download(op, "Preview one receipt page", "Pages are numbered from 1 and default to the first.", "image/jpeg")
    elif endpoint == "find_date":
        result(op, "Suggest the purchase date", "Local text recognition only. Returns an empty string if no date is "
               "found. The receipt stays unchanged.", row(day=EMPTY_DAY), {"day": DAY_1})
    elif endpoint == "edit":
        amount = optional({"anyOf": [MONEY, {"const": ""}]})
        body(op, dict(version=VERSION, archived=BOOL, merchant=text(160), note=text(1000), category=enum(*CATEGORIES),
                      currency=enum("", *CURRENCY["enum"]), amount=amount, vat=amount, day=optional(EMPTY_DAY),
                      period=optional({"anyOf": [MONTH, {"const": ""}]})),
             dict(version=1, merchant="Café", amount="22.50", currency="CHF", day=DAY_1), ["version"])
        result(op, "Update or archive a receipt",
               "If archived is supplied only the folder changes. Otherwise day must match period. An amount needs "
               "a currency. VAT cannot exceed the amount. Clear period with null.", "Receipt", dict(SCAN, version=2))
    elif endpoint == "delete_receipt":
        body(op, {"version": VERSION}, {"version": 1}, ["version"])
        result(op, "Permanently delete a receipt", "Deletes the stored original and metadata. Archive to retain it.", code=204)
    elif endpoint in ("export", "export_count"):
        params(op, folder=FOLDER, start=DAY, end=DAY, uploaded_by=ID)
        description = "Use both start and end or neither. A month-only receipt matches any overlap with the date range."
        if endpoint == "export_count":
            result(op, "Count matching receipts", description, row(count=COUNT), {"count": 3})
        else:
            archive = path.endswith(".zip")
            download(op, "Export originals and index" if archive else "Export the receipt index",
                     description, ZIP if archive else XLSX)
    else:
        raise ValueError(endpoint)


def projects(op, endpoint, method):
    if endpoint == "project_list":
        result(op, "List projects", "Includes status, budgets and total recorded seconds.", array("Project"), [PROJECT])
    elif endpoint == "save_project":
        create = method == "POST"
        fields = dict(name=text(160, True), customer=text(160), budget_minutes=optional(ID), status=STATUS)
        if not create:
            fields.update(version=VERSION)
        body(op, fields, {"name": PROJECT["name"], "budget_minutes": 600} if create else
             {"version": 1, "budget_minutes": 600}, ["name" if create else "version"])
        result(op, "Create a project" if create else "Edit a project",
               "The customer label is plain text. Use null for an unlimited budget.", "Project",
               dict(PROJECT, seconds=0) if create else dict(PROJECT, version=2), 201 if create else 200)
    elif endpoint in ("timesheet", "export"):
        params(op, project_id=ID, user_id=ID, start=DAY, end=DAY)
        if endpoint == "export":
            download(op, "Export completed time entries", "Optional inclusive date, employee and project filters.", XLSX)
            return
        params(op, page=ID)
        schema = row(entries=array("TimeEntry"), count=COUNT, seconds=COUNT, billable=COUNT, page=ID, pages=ID,
                     projects=array("Project"), timer=optional("TimeEntry"), today=DAY)
        people = [{"id": 5, "name": "Alex"}]
        result(op, "Read the timesheet", "Totals are seconds for the filtered period. Each page has up to 20 entries. "
               "Filter by project_id to obtain a fingerprint when billable work is available.",
               extra(schema, employees=array(PERSON), available=COUNT, assignees=array(PERSON), my_id=ID, fingerprint=TEXT),
               dict(entries=[ENTRY], count=1, seconds=3600, billable=3600, page=1, pages=1, projects=[PROJECT],
                    timer=None, today=DAY_1, employees=people, available=3600, assignees=people, my_id=5))
    elif endpoint == "save_entry":
        if method == "DELETE":
            body(op, {"version": VERSION}, {"version": 1}, ["version"])
            result(op, "Delete a time entry", "Only completed, unbilled entries are editable.", code=204)
            return
        create = method == "POST"
        fields = dict(project_id=ID, day=DAY, description=text(1000), billable=BOOL, seconds=interval(1, 86400), user_id=ID)
        if not create:
            fields.update(version=VERSION)
        body(op, fields, dict(project_id=3, day=DAY_1, seconds=3600, billable=True) if create else
             dict(version=1, description="Design"), ["project_id", "day", "seconds"] if create else ["version"])
        result(op, "Log completed work" if create else "Edit a time entry",
               "Choose an active project and a date no later than today. Manual entries can be assigned to a "
               "project team member. Running or already billed work is locked.", "TimeEntry",
               ENTRY if create else dict(ENTRY, version=2), 201 if create else 200)
    elif endpoint == "start":
        body(op, dict(project_id=ID, description=text(1000), billable=BOOL), {"project_id": 3}, ["project_id"])
        result(op, "Start a timer", "One running timer per user and workspace. Use its id to stop it.", "TimeEntry",
               dict(ENTRY, seconds=None, elapsed=0, editable=False, reassignable=False), 201)
    elif endpoint == "stop":
        result(op, "Stop a timer", "Only the running timer of the authorizing user can be stopped.", "TimeEntry",
               dict(ENTRY, reassignable=False, version=2))
    elif endpoint == "draft":
        body(op, dict(user_id=ID, start=DAY, end=DAY, rate=DECIMAL, tax=PERCENT, taxes=TAXES,
                      fingerprint=TEXT, version=VERSION, timesheet=BOOL, include_employees=BOOL, customer={
                          "$ref": "#/components/schemas/Customer"}),
             dict(version=1, rate="120.00", fingerprint="replace-with-timesheet-fingerprint", timesheet=True),
             ["version", "rate", "fingerprint"])
        result(op, "Draft an invoice for project hours", "Pass the project version, positive hourly rate and fingerprint "
               "from the same filtered timesheet. Include the entire latest customer record when selecting a contact. "
               "Employee names require timesheet=true. The selected work is linked to the new draft.",
               row(id=ID, url=TEXT), {"id": 142, "url": "/invoices/142/edit"}, 201)
    else:
        raise ValueError(endpoint)


def reports(op, endpoint, path):
    if endpoint == "export_customers":
        params(op, filing={**enum("active", "archived"), "default": "active"})
        download(op, "Export customer records", "Choose the active or archived folder.", XLSX)
        return
    params(op, start=DAY, end=DAY, currency=enum("all", *CURRENCY["enum"]))
    description = "Supply both dates or neither. Defaults to the last 90 days."
    if endpoint == "export_business":
        download(op, "Export a business report", description + " Defaults to the profile currency. "
                 "May include confidential payroll costs.", PDF if path.endswith(".pdf") else XLSX)
    else:
        params(op, status=enum("outstanding", "received", "overdue", "paid", "partial", "open"),
               cancelled=enum("1"))
        download(op, "Export an invoice register" if path.endswith(".csv") else "Export invoice PDFs",
                 description + " cancelled=1 includes cancelled documents only without a status filter.",
                 ZIP if path.endswith(".zip") else "text/csv")
