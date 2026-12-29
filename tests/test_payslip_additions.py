"""Named gross and net additions, defaults, snapshots and payslip messages."""

from io import BytesIO

from playwright.sync_api import expect
from pypdf import PdfReader
from test_backend import app, register  # noqa: F401
from test_business_api import STATEMENT, credentials
from test_management import workspace  # noqa: F401
from test_payroll import API, PEOPLE, confirm, employee, review
from test_payroll_ui import fits_screen

ITEMS = [
    {"kind": "supplement", "label": "Nachtschicht", "amount": "75.50"},
    {"kind": "allowance", "label": "Ausbildungszulage", "amount": "125.25"},
    {"kind": "expense", "label": "Zugfahrt", "amount": "42.50"},
]
NOTE = "Überweisung am 25. Januar.\nDanke <b>Anna</b>!"


def pdf_text(data):
    return "\n".join(p.extract_text() for p in PdfReader(BytesIO(data)).pages)


def test_named_items_and_note_across_payroll_and_generated_documents(app):
    user = register(app)
    person = employee(user, additions=ITEMS, reimbursement="17.20")
    pid = person["id"]
    assert person["additions"] == ITEMS
    period = dict(employee_id=pid, start="2026-01-01", end="2026-01-31", note=NOTE)
    values = user.post(API + "/calculate", json=period).json
    assert values["gross"] == "5200.75" and values["net"] == "4875.92"
    assert values["reimbursement"] == "59.70" and values["payout"] == "4935.62"
    assert [item["amount"] for item in values["expenses"]] == ["17.20", "42.50"]

    result = user.post(API + "/generate", json=period)
    sid = result.headers["X-Payslip-ID"]
    inputs = user.get(f"{API}/generated/{sid}").json
    assert inputs["additions"] == ITEMS and inputs["note"] == NOTE
    assert user.post(API + "/generate", json=inputs).headers["X-Payslip-ID"] == sid
    batch, (row,) = review(user, pid, note=NOTE)
    assert row["basis"]["ahv"] == "5075.50"
    assert row["cost"] == "5585.28" and row["payout"] == values["payout"]
    changed = dict(batch, entries=[dict(employee_id=pid, note=NOTE, additions=[])])
    assert user.post(API + "/confirm", json=changed).status_code == 409
    slip, = confirm(user, batch)
    assert user.get("/api/expenses?month=2026-01&currency=CHF").json["total"] == "5585.28"

    assert user.put(f"{PEOPLE}/{pid}", json={"version": person["version"], "additions": []}).status_code == 200
    for document in (result, user.get(f"/payroll/{slip['id']}.pdf"), user.get(f"/payroll/generated/{sid}.pdf")):
        content = pdf_text(document.data)
        for literal in [item["label"] for item in ITEMS] + NOTE.splitlines():
            assert literal in content
    assert user.post(API + "/calculate", json=inputs).json["payout"] == values["payout"]
    new = user.post(API + "/calculate", json=dict(period, note="")).json
    assert new["note"] == "" and new["payout"] == "4697.20"


def test_payslip_additions_reject_invalid_and_preserve_employee_defaults(app):
    user = register(app)
    person = employee(user, salary=0, pay_type="hourly", hourly_rate="25", hours=100, additions=ITEMS)
    period = dict(employee_id=person["id"], start="2026-01-11", end="2026-01-14")
    for invalid in (None, {}, [None], ITEMS * 11, [{}], [dict(ITEMS[0], label=" ")],
                    [dict(ITEMS[0], label="A"*81)], [dict(ITEMS[0], private=True)],
                    [dict(ITEMS[0], kind="salary")], [dict(ITEMS[0], amount="-75")],
                    [dict(ITEMS[0], amount="0")], [dict(ITEMS[0], amount="2.235")]):
        assert user.post(API + "/generate", json=dict(period, additions=invalid)).status_code == 422
    assert user.post(API + "/generate", json=dict(period, note="a"*601)).status_code == 422
    assert user.post(API + "/calculate", json=dict(period, additions=[])).json["gross"] == "2500.00"
    assert user.post(API + "/calculate", json=period).json["gross"] == "2700.75"

    secret = credentials(user, "payroll")
    custom = dict(period, note=NOTE, additions=[dict(ITEMS[2], label="Hotel")])
    response = app.test_client().post(STATEMENT, headers=secret, json=custom)
    content = pdf_text(response.data)
    assert "Hotel" in content and "25. Januar" in content and "Zugfahrt" not in content
    assert user.get(f"{PEOPLE}/{person['id']}/history").json == []
    assert user.get(API).json["employees"] == [person]


def test_named_item_mobile_edit_default_and_monthly_adjustments(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 360, "height": 800})
    page.goto(live_url + "/payroll")
    page.get_by_role("button", name="Add employee").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Full name").fill("Eva Sample")
    dialog.get_by_label("Monthly salary").fill("5000")
    dialog.get_by_text("Allowances & expenses", exact=True).click()
    dialog.get_by_role("button", name="Add allowance").click()
    dialog.get_by_label("Item name").fill("Night shift")
    dialog.get_by_label("Item type").select_option("supplement")
    dialog.get_by_label("Amount in CHF").fill("100")
    fits_screen(page)
    dialog.get_by_role("button", name="Save", exact=True).click()
    sheet = page.locator(".pr-generator")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 4,773.60")
    sheet.get_by_label("Payslip note").fill("Bank transfer on 25 January")
    sheet.get_by_text("Adjust this payslip").click()
    sheet.get_by_role("button", name="Add expense").click()
    sheet.get_by_label("Item name").last.fill("Taxi")
    sheet.get_by_label("Amount in CHF").last.fill("25,70")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 4,799.30")
    fits_screen(page)
    with page.expect_download() as download:
        sheet.get_by_role("button", name="Create PDF").click()
    content = pdf_text(download.value.path().read_bytes())
    assert "Night shift" in content and "Taxi" in content and "25 January" in content
    sheet.get_by_role("button", name="Review & record expense").click()
    page.get_by_role("button", name="Adjust this month").click()
    edit = page.get_by_role("dialog", name="Adjust this month")
    expect(edit.get_by_label("Item name").last).to_have_value("Taxi")
    edit.get_by_role("button", name="Remove item").last.click()
    edit.get_by_role("button", name="Recalculate").click()
    expect(dialog.locator(".pr-payout")).to_contain_text("CHF 4,773.60")
    expect(dialog).to_contain_text("Bank transfer on 25 January")
    expect(dialog).not_to_contain_text("Taxi")
    dialog.get_by_role("button", name="Cancel").click()
    expect(sheet.get_by_label("Item name").last).to_have_value("Taxi")
    sheet.get_by_role("button", name="Next month").click()
    expect(sheet.get_by_label("Payslip note")).to_have_value("")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 4,773.60")
