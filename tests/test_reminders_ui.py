"""Reminder actions with real CSRF tokens, disposable invoices and local-only mail drafts."""
from email import policy
from email.parser import BytesParser

from playwright.sync_api import expect


def test_reminder_shortcut_history_and_payment(page, live_url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6500)
    page.set_viewport_size({"width": 375, "height": 740})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices")
    page.get_by_role("link", name="Create reminder · INV-1047").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("First reminder")
    expect(dialog.locator(".mg-reminder-early")).to_be_visible()
    expect(dialog.get_by_label("Optional fee")).to_have_value("")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_label("Optional fee").fill("15,25")
    expect(dialog.locator(".mg-reminder-total")).to_contain_text("CHF 2,609.65")
    dialog.get_by_label("Reminder text").fill("Please settle the balance.")
    dialog.get_by_role("button", name="Create reminder").click()
    expect(page.locator(".mg-balance")).to_contain_text("CHF 2,609.65")
    expect(page.locator(".mg-data")).to_contain_text("CHF 2,594.40")
    expect(page.locator(".mg-data")).to_contain_text("CHF 15.25")
    expect(page.locator(".mg-head")).to_contain_text("INV-1047")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.reload()
    expect(page.locator(".mg-reminders h2")).to_have_text("First reminder")
    page.get_by_role("button", name="Record payment").click()
    expect(dialog.get_by_label("Amount")).to_have_value("2609.65")
    dialog.get_by_label("Amount").fill("100.00")
    dialog.get_by_role("button", name="Record payment").click()
    expect(page.locator(".mg-reminders")).to_contain_text("CHF 2,509.65")
    expect(page.locator(".mg-reminders")).to_contain_text("The PDF still shows CHF 2,609.65")
    expect(page.get_by_role("button", name="Share reminder")).to_have_count(0)
    page.get_by_role("button", name="Record payment").click()
    expect(dialog.get_by_label("Amount")).to_have_value("2509.65")
    dialog.get_by_role("button", name="Record payment").click()
    expect(page.locator(".mg-reminders")).to_contain_text("Archived · Paid")
    expect(page.get_by_role("button", name="Create reminder")).to_have_count(0)
    expect(page.get_by_role("button", name="Share reminder")).to_have_count(0)
    expect(page.get_by_role("link", name="First reminder PDF")).to_be_visible()
    page.goto(live_url + "/invoices")
    row = page.locator("tbody tr").filter(has_text="INV-1047")
    expect(row).to_contain_text("1st reminder")
    expect(row.get_by_role("link", name="Create reminder · INV-1047")).to_have_count(0)
    assert not errors


def test_reminder_local_draft_and_final_stage(page, live_url):
    page.set_default_timeout(7000)
    page.add_init_script("Object.defineProperty(navigator,'share',{value:undefined})")
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/invoices/2")
    dialog = page.get_by_role("dialog")
    for step, title in enumerate(("First reminder", "Second reminder", "Final reminder"), 1):
        page.get_by_role("button", name="Create reminder").click()
        expect(dialog).to_contain_text(title)
        if step == 1:
            expect(dialog.locator(".mg-reminder-early")).to_be_hidden()
        assert dialog.get_by_label("Reminder text").input_value().strip()
        dialog.get_by_role("button", name="Create reminder").click()
        expect(page.locator(".mg-reminders h2")).to_have_text(title)
    expect(page.get_by_role("button", name="Create reminder")).to_have_count(0)
    page.locator(".mg-reminders summary").click()
    expect(page.locator(".mg-reminders details a")).to_have_count(3)
    page.get_by_role("button", name="Share reminder").click()
    expect(dialog.locator("a[download]")).to_have_text("INV-1042-reminder-3.pdf")
    expect(dialog.get_by_role("link", name="Connect your mailbox")).to_be_visible()
    dialog.get_by_label("Recipient").fill("accounting@example.test")
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Download draft").click()
    draft = BytesParser(policy=policy.default).parsebytes(download.value.path().read_bytes())
    assert draft["Subject"] == "Final reminder INV-1042"
    assert draft["To"] == "accounting@example.test" and draft["X-Unsent"] == "1"
    assert [p.get_filename() for p in draft.iter_attachments()] == ["INV-1042-reminder-3.pdf"]
