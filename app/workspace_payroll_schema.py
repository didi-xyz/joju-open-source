"""Contracts for the separate payslip generator and monthly CHF payroll ledger."""
from .salary import ADDITION_KINDS, PAY_TYPES, RECURRING, STANDARD
from .workspace_catalog_schema import EMAIL, PERCENT
from .workspace_contract import (
    BOOL, COUNT, DAY, DAY_1, DAY_2, ID, LANG, PDF, STAMP, TEXT, TIME, VERSION, ZIP, array, body,
    download, enum, extra, params, ref, result, row, text,
)

PERIOD = {**TEXT, "pattern": r"^202[67]-(0[1-9]|1[0-2])$", "example": "2027-04"}
CHF = {**TEXT, "pattern": r"^[0-9]{1,7}(\.[0-9]{1,2})?$", "description": "CHF up to 9999999.99."}
HOURS = {**TEXT, "pattern": r"^[0-9]{1,5}(\.[0-9]{1,2})?$"}
EMPLOYMENT_DAY = {"anyOf": [DAY, {"const": ""}]}
REGULAR = dict(allowances=CHF, reimbursement=CHF, supplement=CHF, vacation_rate=PERCENT, holiday_rate=PERCENT,
               thirteenth=BOOL, additions=array("Addition", maxItems=30), pay_type=enum(*PAY_TYPES), salary=CHF,
               hourly_rate=CHF, hours=HOURS, deductions=array("DeductionRule", maxItems=30))
PERSON = dict(**REGULAR, number=text(32), name=text(120, True), job=text(100), address=text(240), email=EMAIL,
              language=LANG, archived=BOOL, start_date=EMPLOYMENT_DAY, end_date=EMPLOYMENT_DAY,
              ahv_number={**text(24), "description": "Optional Swiss 756 identifier with a valid EAN-13 check digit."},
              accident_rate=PERCENT, sickness_rate=PERCENT, employer_rate=PERCENT, pension=CHF, withholding=CHF,
              employer_pension=CHF)
PERIOD_PAY = dict(**REGULAR, employee_id=ID, note=text(600), bonus=CHF)
SINGLE = dict(**PERIOD_PAY, start=DAY, end=DAY)
LEDGER = dict(**PERIOD_PAY, pension=CHF, employer_pension=CHF, withholding=CHF, deduction=CHF, employer_extra=CHF,
              ahv_base=CHF, insured_base=CHF)
TOTALS = dict(earnings=array("PayLine"), deductions=array("PayLine"), gross=TEXT, deducted=TEXT, net=TEXT,
              reimbursement=TEXT, payout=TEXT, note=TEXT)

EMPLOYEE = dict(**RECURRING, id=3, version=1, archived=False, name="Alex Beispiel", email="alex@example.test",
                number="A03", job="", language="de", start_date="", end_date="", address="", ahv_number="",
                pay_type="monthly", salary="5000.00", hourly_rate="0.00", hours="0", accident_rate="0",
                sickness_rate="0", employer_rate="0", pension="0.00", employer_pension="0.00", withholding="0.00",
                deductions=[dict(code="ahv", kind="percent", value="5.3"), dict(code="alv", kind="percent", value="1.1")])
IDENTITY = dict(employee_id=3, number="A03", name=EMPLOYEE["name"], month="2027-04")
SLIP = dict(**IDENTITY, id=19, email=EMPLOYEE["email"], revision=1, voided=False, reason="", created_at=STAMP,
            gross="5000.00", net="4680.00", payout="4680.00", cost="5320.00")
PAY = dict(earnings=[dict(code="salary", label="Monatslohn", base="", rate="", amount="5000.00")],
           deductions=[dict(code="ahv", label="AHV/IV/EO", base="5000.00", rate="5.3", amount="265.00"),
                       dict(code="alv", label="ALV", base="5000.00", rate="1.1", amount="55.00")],
           gross="5000.00", deducted="320.00", net="4680.00", reimbursement="0.00", payout="4680.00", note="")


def schemas():
    rule = extra(row(kind=enum("fixed", "percent"), value={"anyOf": [PERCENT, CHF]}),
                 code=enum(*STANDARD, "custom"), label=text(80, True))
    rule["additionalProperties"] = False
    rule["description"] = "One rule per standard code. Custom deductions require a label. Percentages cannot exceed 100."
    rule["allOf"] = [
        {"if": {"properties": {"code": {"const": "custom"}}}, "then": {"required": ["label"]}},
        {"if": {"properties": {"kind": {"const": "percent"}}}, "then": {"properties": {"value": PERCENT}},
         "else": {"properties": {"value": CHF}}},
    ]
    return {
        "Addition": {**row(kind=enum(*ADDITION_KINDS), label=text(80, True), amount={
            **CHF, "not": {"pattern": r"^0+(\.0+)?$"}}), "additionalProperties": False},
        "DeductionRule": rule,
        "Employee": row(id=ID, version=VERSION, **PERSON),
        "PayLine": extra(row(code=TEXT, label=TEXT, amount=TEXT, base=TEXT, rate=TEXT), hours=TEXT, hourly_rate=TEXT),
        "PayrollEntry": {"type": "object", "properties": LEDGER, "required": ["employee_id"], "additionalProperties": False},
        "PayrollPreview": extra(row(**TOTALS, employee_id=ID, number=TEXT, name=TEXT, month=PERIOD,
                                    employer=array("PayLine"), charges=TEXT, cost=TEXT, warnings=array(TEXT),
                                    basis=row(days=COUNT, ahv=TEXT, insured=TEXT, carry=TEXT)), expenses=array("PayLine")),
        "Payslip": row(id=ID, employee_id=ID, name=TEXT, email=TEXT, number=TEXT, month=PERIOD, revision=ID,
                       voided=BOOL, reason=TEXT, created_at=TIME, gross=TEXT, net=TEXT, payout=TEXT, cost=TEXT),
        "PayslipInputs": {"type": "object", "properties": SINGLE, "required": ["employee_id", "start", "end"]},
    }


def payroll(op, endpoint, method):
    if endpoint == "overview":
        params(op, month=PERIOD)
        result(op, "Read Swiss payroll for one month", "Contains sensitive employee details, including archived "
               "employees and recorded payslips. Requires a Swiss company. Defaults to the current month.",
               row(employees=array("Employee"), payslips=array("Payslip")), dict(employees=[EMPLOYEE], payslips=[SLIP]))
    elif endpoint == "employee":
        create = method == "POST"
        rules = {"if": {"properties": {"pay_type": {"const": "monthly"}}}, "then": {"required": ["salary"]},
                 "else": {"required": ["hourly_rate"]}} if create else {}
        body(op, PERSON if create else dict(**PERSON, version=VERSION, id=ID),
             dict(name=EMPLOYEE["name"], salary="5000.00", pay_type="monthly") if create else
             dict(version=1, email="alex@example.test"), ["name" if create else "version"], **rules)
        result(op, "Create an employee" if create else "Update an employee",
               "Monthly pay requires a positive salary and hourly pay a positive hourly_rate. "
               "Dates must be chronological. Send a complete deductions or additions list to replace it.",
               "Employee", EMPLOYEE if create else dict(EMPLOYEE, version=2), 201 if create else 200)
    elif endpoint == "history":
        generated = row(id=ID, employee_id=ID, name=TEXT, email=TEXT, month=TEXT, created_at=TIME, gross=TEXT,
                        net=TEXT, payout=TEXT, start=DAY, end=DAY, generated={"const": True}, can_delete=BOOL)
        recorded = {"allOf": [ref("Payslip"), row(generated={"const": False}, can_delete=BOOL)]}
        result(op, "Read an employee’s payslip history", "Newest period first. Use generated to select the PDF URL "
               "and can_delete to determine whether a selected copy may be removed.",
               array({"oneOf": [recorded, generated]}), [dict(SLIP, generated=False, can_delete=False)])
    elif endpoint == "delete_slip":
        item = {**row(id=ID, generated=BOOL, created_at=TIME), "additionalProperties": False}
        body(op, {"slips": array(item, minItems=1, maxItems=500, uniqueItems=True)},
             {"slips": [dict(id=19, generated=True, created_at=STAMP)]}, ["slips"])
        result(op, "Delete selected generated or voided payslips",
               "Copy id, generated and created_at exactly from the employee’s history. Recorded salaries "
               "must be voided first. A failed batch deletes nothing.", code=204)
    elif endpoint in ("calculate_document", "generate_document", "generated_pdf", "pdf"):
        if endpoint in ("calculate_document", "generate_document"):
            body(op, {**SINGLE, "version": VERSION}, dict(employee_id=3, version=1, start=DAY_1, end=DAY_2),
                 ["employee_id", "start", "end"])
        if endpoint == "calculate_document":
            result(op, "Calculate one payslip without booking payroll",
                   "Use any inclusive date range. Employee defaults apply unless overridden. Only eligible full months "
                   "are bookable. This does not save a copy.",
                   row(**TOTALS, start=DAY, end=DAY, expenses=array("PayLine"), regular=BOOL, bookable=BOOL, partial_month=BOOL),
                   dict(**PAY, start=DAY_1, end=DAY_2, expenses=[], regular=True, bookable=True, partial_month=False))
            return
        if endpoint == "generate_document":
            download(op, "Generate and save a payslip PDF",
                     "Use the same period inputs as calculate. Reuses identical snapshots. This does not post "
                     "a payroll expense. Read the saved copy ID from the X-Payslip-ID header.", PDF)
        else:
            download(op, "Download a generated payslip" if endpoint == "generated_pdf" else "Download a recorded payslip",
                     "Use the matching ID from the employee’s history.", PDF)
        if endpoint != "pdf":
            op["responses"]["200"]["headers"] = {"X-Payslip-ID": {"schema": ID, "example": 19}}
    elif endpoint == "generated_inputs":
        result(op, "Reuse saved payslip inputs",
               "Returns the period and pay overrides used for this generated copy. Review the current employee version.",
               "PayslipInputs", dict(**RECURRING, employee_id=3, start=DAY_1, end=DAY_2, salary="5000.00",
                                    pay_type="monthly", deductions=EMPLOYEE["deductions"], bonus="0.00", note=""))
    elif endpoint in ("preview", "confirm"):
        inputs = dict(month=PERIOD, entries=array("PayrollEntry", minItems=1, maxItems=100))
        example = dict(month="2027-04", entries=[dict(employee_id=3)])
        if endpoint == "confirm":
            inputs["token"] = text(256, True)
            example["token"] = "replace-with-payroll-preview-token"
        body(op, inputs, example, list(inputs))
        if endpoint == "preview":
            preview = dict(**PAY, **IDENTITY, charges="320.00", cost="5320.00", warnings=[],
                           employer=PAY["deductions"], basis=dict(days=30, ahv="5000.00", insured="5000.00", carry="0.00"))
            result(op, "Preview a monthly payroll run", "One entry per employee. Review amounts and warnings before "
                   "posting. The confirmation token expires in 15 minutes.",
                   row(rows=array("PayrollPreview"), token=TEXT), {"rows": [preview], "token": "example-review-token"})
        else:
            result(op, "Record the reviewed payroll run", "Submit the same month and entries with the token from preview. "
                   "Posts payroll costs. Reload the preview if any input changed.", row(payslips=array("Payslip")),
                   {"payslips": [SLIP]}, 201)
    elif endpoint == "void":
        body(op, {"reason": text(300, True)}, {"reason": "Incorrect hours"}, ["reason"])
        result(op, "Void a recorded payslip", "Void the latest non-voided payslip of the employee’s year first.",
               "Payslip", dict(SLIP, voided=True, reason="Incorrect hours"))
    elif endpoint == "export":
        params(op, required=["month"], month=PERIOD)
        download(op, "Export monthly payslips", "Download up to 100 non-voided recorded payslips for one month.", ZIP)
        op["responses"]["413"] = {"$ref": "#/components/responses/Failure413"}
    else:
        raise ValueError(endpoint)
