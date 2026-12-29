"""Real browser payroll workflows with an isolated, seeded Swiss company."""
from email import policy
from email.parser import BytesParser
from zipfile import ZipFile

from playwright.sync_api import expect
from pypdf import PdfReader

from test_management import workspace  # noqa: F401


def employee(page, name, salary="5'000,00"):
    page.get_by_role("button", name="Add employee").click()
    form = page.get_by_role("dialog")
    form.get_by_label("Full name").fill(name)
    form.get_by_label("Monthly salary").fill(salary)
    form.get_by_label("Email address").fill("employee@example.org")
    form.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator(".pr-payroll")).to_contain_text(name)
    expect(page.get_by_role("button", name="Add employee")).to_be_visible()


def issue(page, label="Issue payslip"):
    form = page.get_by_role("dialog")
    submit = form.get_by_role("button", name=label)
    expect(submit).to_be_disabled()
    form.get_by_role("checkbox").check()
    submit.click()
    expect(form).not_to_be_visible()


def fits_screen(page):
    assert page.locator(".main-scroll, dialog[open], .pr-card:visible").evaluate_all(
        "elements => elements.every(e => e.scrollWidth <= e.clientWidth)"
    )


def test_payroll_mobile_review_reissue_archive(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/payroll")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    employee(page, "Emilie Huber")
    fits_screen(page)
    page.locator(".pr-tabs").get_by_text("Month").click()
    page.get_by_role("button", name="Review", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.locator(".pr-payout")).to_contain_text("CHF 4,680.00")
    fits_screen(page)
    dialog.get_by_role("checkbox").check()
    dialog.get_by_role("button", name="Adjust this month").click()
    adjust = page.get_by_role("dialog", name="Adjust this month")
    adjust.get_by_label("Bonus").fill("100")
    adjust.get_by_label("Expense reimbursement").fill("12,50")
    adjust.get_by_label("Payslip note").fill("December bonus")
    adjust.get_by_label("Other net deduction").fill("6000")
    adjust.get_by_role("button", name="Recalculate").click()
    expect(adjust.get_by_role("alert")).to_contain_text("Deductions exceed gross pay")
    adjust.get_by_label("Other net deduction").fill("")
    adjust.get_by_role("button", name="Recalculate").click()
    expect(adjust).not_to_be_visible()
    expect(dialog).to_contain_text("December bonus")
    expect(dialog.locator(".pr-payout")).to_contain_text("CHF 4,786.10")
    issue(page)
    expect(page.locator(".pr-totals")).to_contain_text("CHF 5,438.90")
    fits_screen(page)
    page.locator(".pr-tabs").get_by_text("History").click()
    expect(page.locator(".pr-history")).to_contain_text("CHF 4,786.10")
    page.get_by_role("button", name="Void payslip").click()
    dialog.get_by_label("Reason").fill("Incorrect bonus")
    dialog.get_by_role("button", name="Void payslip").click()
    expect(page.locator(".pr-history")).to_contain_text("Incorrect bonus")
    expect(page.get_by_role("button", name="Share")).not_to_be_visible()
    page.locator(".pr-tabs").get_by_text("Month").click()
    page.get_by_role("button", name="Review", exact=True).click()
    expect(dialog.locator(".pr-payout")).to_contain_text("CHF 4,680.00")
    issue(page)
    page.locator(".pr-tabs").get_by_text("History").click()
    expect(page.locator(".pr-history")).to_have_count(2)
    page.get_by_role("button", name="Edit employee").click()
    dialog.get_by_role("button", name="Archive").click()
    expect(page.get_by_label("Show archived")).to_be_checked()
    page.get_by_label("Show archived").uncheck()
    expect(page.get_by_text("No employees to display.")).to_be_visible()
    page.get_by_label("Show archived").check()
    page.get_by_role("button", name="Edit employee").click()
    dialog.get_by_role("button", name="Restore").click()
    expect(page.get_by_label("Show archived")).not_to_be_visible()
    fits_screen(page)


def test_batch_review_and_new_month(workspace, live_url):
    page = workspace
    page.goto(live_url + "/payroll")
    employee(page, "Luca Weber")
    employee(page, "Emilie Huber", "4000")
    page.locator(".pr-tabs").get_by_text("Month").click()
    page.get_by_label("Payroll month").select_option("2026-01")
    page.get_by_role("button", name="Review payroll").click()
    expect(page.locator(".pr-preview")).to_have_count(2)
    page.get_by_role("button", name="Exclude from this run").first.click()
    expect(page.locator(".pr-preview")).to_have_count(1)
    page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Review payroll").click()
    expect(page.locator(".pr-preview")).to_have_count(2)
    issue(page, "Issue payslips")
    expect(page.locator(".pr-totals")).to_contain_text("CHF 9,000.00")
    report = page.locator(".pr-totals a").get_attribute("href")
    assert "view=business" in report and "start=2026-01-01" in report and "end=2026-01-31" in report
    assert "9,576.00" in page.request.get(live_url + report).text()
    expect(page.locator(".pr-payroll .pr-status")).to_have_count(2)
    page.get_by_role("button", name="Next month").click()
    expect(page.get_by_label("Payroll month")).to_have_value("2026-02")
    expect(page.get_by_role("button", name="Review payroll")).to_be_visible()
    expect(page.locator(".pr-payroll .pr-status")).to_have_count(0)
    fits_screen(page)


def test_payroll_language_and_employee_edits(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(live_url + "/payroll")
    employee(page, "Léonie Martin")
    page.locator(".pr-tabs").get_by_text("Employees").click()
    page.get_by_role("button", name="Edit employee · Léonie Martin").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Monthly salary").fill("5,000")
    dialog.get_by_role("button", name="Save").click()
    expect(dialog.get_by_role("alert")).to_contain_text("Check the CHF amounts")
    dialog.get_by_label("Monthly salary").fill("5000")
    dialog.locator("summary").first.click()
    dialog.get_by_label("Standard deductions").select_option("pension")
    dialog.get_by_label("Occupational pension").fill("200")
    dialog.get_by_label("Standard deductions").select_option("accident")
    dialog.get_by_label("Non-occupational accident").fill("0,95")
    dialog.get_by_text("Employer contributions").click()
    dialog.get_by_label("Other charges").fill("1.3")
    dialog.get_by_text("Address, language and dates").click()
    dialog.get_by_label("Payslip language").select_option("de")
    dialog.get_by_role("button", name="Save").click()
    expect(dialog).not_to_be_visible()
    fits_screen(page)
    for lang, title in [("de", "Lohnabrechnung prüfen"), ("fr", "Vérifier les salaires"), ("it", "Verifica salari")]:
        page.evaluate("lang => api('/api/profile', 'PUT', {language:lang})", lang)
        page.reload()
        page.locator(".pr-tabs button").nth(2).click()
        page.locator(".pr-payroll .btn").click()
        expect(dialog.get_by_role("heading", name=title)).to_be_visible()
        expect(dialog.locator(".pr-payout")).to_contain_text("4'432")
        fits_screen(page)


def test_payslip_download_and_mail_draft(workspace, live_url):
    page = workspace
    page.goto(live_url + "/payroll")
    employee(page, "Luca Weber")
    page.locator(".pr-tabs").get_by_text("Month").click()
    page.get_by_role("button", name="Review", exact=True).click()
    issue(page)
    with page.expect_download() as pdf:
        page.get_by_role("link", name="PDF · Luca").click()
    assert pdf.value.path().read_bytes().startswith(b"%PDF")
    with page.expect_download() as archive:
        page.get_by_role("link", name="Payslips ZIP").click()
    with ZipFile(archive.value.path()) as bundle:
        assert bundle.namelist() == [pdf.value.suggested_filename]
    page.get_by_role("button", name="Share").click()
    expect(page.get_by_label("Recipient")).to_have_value("employee@example.org")
    with page.expect_download() as draft:
        page.get_by_role("button", name="Download email draft").click()
    message = BytesParser(policy=policy.default).parsebytes(draft.value.path().read_bytes())
    assert message["X-Unsent"] == "1"
    assert message["To"] == "employee@example.org"
    attachment, = message.iter_attachments()
    assert attachment.get_content_type() == "application/pdf"
    assert attachment.get_content().startswith(b"%PDF")



def test_generator_fixed_and_hourly_deductions_and_reuse(workspace, live_url):
    page = workspace
    page.set_default_timeout(15000)
    page.set_viewport_size({"width": 375, "height": 810})
    page.goto(live_url + "/payroll")
    employee(page, "Anna Meier", "8000")
    sheet = page.locator(".pr-generator")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 7,488.00")
    sheet.get_by_label("Year").fill("2024")
    sheet.get_by_label("Year").press("Tab")
    sheet.get_by_label("Month", exact=True).select_option("10")
    expect(sheet.locator(".pr-preview-heading")).to_contain_text("October 2024")
    sheet.get_by_text("Adjust this payslip", exact=True).click()
    sheet.get_by_role("button", name="Add deduction", exact=True).click()
    sheet.get_by_label("Deduction name").fill("UVG Extra")
    sheet.get_by_label("UVG Extra").fill("0,15")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 7,476.00")
    sheet.get_by_label("Deduction type").last.select_option("fixed")
    sheet.get_by_label("UVG Extra").fill("15")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 7,473.00")
    sheet.get_by_role("button", name="Save as employee defaults").click()
    expect(sheet.get_by_role("button", name="Save as employee defaults")).not_to_be_visible()
    fits_screen(page)
    for _ in range(2):
        with page.expect_download() as pdf:
            sheet.get_by_role("button", name="Create PDF").click()
        assert "2024-10-01-2024-10-31" in pdf.value.suggested_filename
    sheet.get_by_role("button", name="Custom dates").click()
    sheet.get_by_label("From", exact=True).fill("2024-10-04")
    sheet.get_by_label("To", exact=True).fill("2024-10-19")
    sheet.get_by_text("Adjust this payslip", exact=True).click()
    sheet.get_by_label("Pay type").select_option("hourly")
    sheet.get_by_role("textbox", name="Hourly rate CHF").fill("40,50")
    sheet.get_by_label("Hours worked").fill("80")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 3,017.64")
    sheet.get_by_role("button", name="Share").click()
    expect(page.get_by_label("Recipient")).to_have_value("employee@example.org")
    with page.expect_download() as draft:
        page.get_by_role("button", name="Download email draft").click()
    msg = BytesParser(policy=policy.default).parsebytes(draft.value.path().read_bytes())
    assert "2024-10-04" in msg["Subject"] and msg["To"] == "employee@example.org"
    page.locator(".pr-tabs").get_by_text("History").click()
    expect(page.locator(".pr-history")).to_have_count(2)
    expect(page.get_by_text("PDF only")).to_have_count(2)
    expect(page.get_by_role("button", name="Void payslip")).not_to_be_visible()
    fits_screen(page)
    page.locator(".pr-history").filter(has_text="3,017.64").get_by_role("button", name="Reuse").click()
    expect(sheet.get_by_label("Hours worked")).to_have_value("80")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 3,017.64")
    page.reload()
    sheet.get_by_text("Adjust this payslip", exact=True).click()
    expect(sheet.get_by_label("UVG Extra")).to_have_value("15.00")
    expect(sheet.get_by_label("Pay type")).to_have_value("monthly")


def test_generator_record_expense_and_repeat_pdf(workspace, live_url):
    page = workspace
    page.set_default_timeout(15000)
    page.goto(live_url + "/payroll")
    page.get_by_role("button", name="Add employee").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Full name").fill("Eva Berger")
    dialog.get_by_label("Pay type").select_option("hourly")
    dialog.get_by_role("textbox", name="Hourly rate CHF").fill("35.00")
    dialog.get_by_role("button", name="Save", exact=True).click()
    sheet = page.locator(".pr-generator")
    sheet.get_by_label("Hours worked").fill("40")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 1,310.40")
    sheet.get_by_role("button", name="Review & record").click()
    expect(dialog.locator(".pr-payout")).to_contain_text("CHF 1,310.40")
    issue(page)
    expect(page.locator(".pr-totals")).to_contain_text("CHF 1,489.60")
    page.locator(".pr-tabs").get_by_text("Payslip").click()
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 1,310.40")
    expect(sheet.get_by_role("button", name="Review & record")).not_to_be_visible()
    with page.expect_download() as pdf:
        sheet.get_by_role("button", name="Create PDF").click()
    assert pdf.value.path().read_bytes().startswith(b"%PDF")
    page.locator(".pr-tabs").get_by_text("History").click()
    expect(page.locator(".pr-history")).to_have_count(2)
    expect(page.get_by_text("Recorded", exact=True)).to_be_visible()
    expect(page.get_by_text("PDF only", exact=True)).to_be_visible()


def test_employee_defaults_one_offs_and_mobile_download(workspace, live_url):
    page = workspace
    page.set_default_timeout(12000)
    page.set_viewport_size({"width": 375, "height": 810})
    page.goto(live_url + "/payroll")
    page.get_by_role("button", name="Add employee").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Full name").fill("Sample Employee")
    dialog.get_by_label("Monthly salary").fill("6000")
    dialog.get_by_text("Allowances & expenses", exact=True).click()
    dialog.get_by_label("Family allowances").fill("200")
    dialog.get_by_label("Expense reimbursement").fill("100")
    dialog.get_by_label("Add 1/12").check()
    dialog.get_by_text("Address, language and dates").click()
    dialog.get_by_label("AHV number").fill("7560000000002")
    fits_screen(page)
    dialog.get_by_role("button", name="Save", exact=True).click()
    sheet = page.locator(".pr-generator")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 6,384.00")
    expect(sheet.get_by_role("button", name="Create PDF")).to_be_in_viewport(ratio=1)
    expect(sheet.get_by_label("Monthly salary")).not_to_be_visible()
    sheet.get_by_text("Adjust this payslip").click()
    sheet.get_by_label("One-off bonus").fill("100")
    sheet.get_by_label("Pay supplement").fill("50")
    sheet.get_by_label("Payslip note").fill("This period only")
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 6,524.40")
    sheet.get_by_role("button", name="Save as employee defaults").click()
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 6,524.40")
    with page.expect_download() as pdf:
        sheet.get_by_role("button", name="Create PDF").click()
    first = PdfReader(pdf.value.path()).pages[0].extract_text()
    assert "756.0000.0000.02" in first and "This period only" in first
    sheet.get_by_role("button", name="Next month").click()
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 6,430.80")
    expect(sheet.get_by_text("This period only")).not_to_be_visible()
    page.reload()
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 6,430.80")
    sheet.get_by_text("Adjust this payslip").click()
    expect(sheet.get_by_label("One-off bonus")).to_have_value("")
    sheet.get_by_label("Family allowances").fill("")
    sheet.get_by_label("Expense reimbursement").fill("")
    sheet.get_by_label("Add 1/12").uncheck()
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 5,662.80")
    sheet.get_by_role("button", name="Reset", exact=True).click()
    expect(sheet.locator(".pr-payout")).to_contain_text("CHF 6,430.80")


def test_usual_hours_and_recurring_rates_stay_separate(workspace, live_url):
    page = workspace
    page.set_default_timeout(12000)
    page.set_viewport_size({"width": 320, "height": 720})
    page.goto(live_url + "/payroll")
    page.get_by_role("button", name="Add employee").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Full name").fill("Hourly Sample")
    dialog.get_by_label("Pay type").select_option("hourly")
    dialog.get_by_label("Hourly rate CHF").fill("30")
    dialog.get_by_label("Usual hours").fill("80")
    dialog.get_by_text("Allowances & expenses", exact=True).click()
    dialog.get_by_label("Vacation pay").fill("8,33")
    dialog.get_by_label("Public holiday pay").fill("3.45")
    dialog.get_by_role("button", name="Save", exact=True).click()
    sheet = page.locator(".pr-generator")
    expect(sheet.locator(".pr-subtotal").first).to_contain_text("CHF 2,682.72")
    sheet.get_by_label("Year").fill("2026")
    sheet.get_by_label("Year").press("Tab")
    sheet.get_by_label("Month", exact=True).select_option("05")
    expect(sheet.locator(".pr-preview-heading")).to_contain_text("May 2026")
    sheet.get_by_label("Hours worked").fill("100")
    expect(sheet.locator(".pr-subtotal").first).to_contain_text("CHF 3,353.40")
    save = sheet.get_by_role("button", name="Save as employee defaults")
    expect(save).not_to_be_visible()
    sheet.get_by_text("Adjust this payslip").click()
    sheet.get_by_label("Pay supplement").fill("100")
    expect(sheet.locator(".pr-subtotal").first).to_contain_text("CHF 3,453.40")
    save.click()
    expect(save).not_to_be_visible()
    expect(sheet.get_by_label("Hours worked")).to_have_value("100")
    sheet.get_by_role("button", name="Next month").click()
    expect(sheet.get_by_label("Hours worked")).to_have_value("80")
    expect(sheet.locator(".pr-subtotal").first).to_contain_text("CHF 2,782.72")
    fits_screen(page)
    sheet.get_by_role("button", name="Review & record").click()
    expect(dialog.locator(".pr-subtotal").first).to_contain_text("2,782.72")
    dialog.get_by_role("button", name="Adjust this month").click()
    adjust = page.get_by_role("dialog", name="Adjust this month")
    adjust.get_by_label("Vacation pay").fill("0")
    adjust.get_by_role("button", name="Recalculate").click()
    expect(dialog.locator(".pr-subtotal").first).to_contain_text("2,582.80")
    fits_screen(page)
