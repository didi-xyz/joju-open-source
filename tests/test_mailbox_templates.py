"""Mailbox settings use the local TLS fixture. Previewing or saving never sends mail."""

import json

from playwright.sync_api import expect
from test_company_delivery import ADDRESS, HOST, PASSWORD, SETTINGS
from test_company_delivery import smtp  # noqa: F401
from test_management import workspace  # noqa: F401


def connect_mailbox(page, live_url):
    page.goto(live_url + SETTINGS)
    page.get_by_label("Email address").fill(ADDRESS)
    page.get_by_label("Outgoing server").fill(HOST)
    page.get_by_label("App password").fill(PASSWORD)
    page.get_by_role("button", name="Verify and connect").click()
    expect(page.get_by_role("heading", name=ADDRESS)).to_be_visible()
    # The redirected settings page can paint the heading before app.js loads.
    page.wait_for_function("typeof window.api === 'function'")


def test_insert_preview_save_and_restore(workspace, live_url, smtp):
    page = workspace
    connect_mailbox(page, live_url)
    form = page.locator("#templates")
    invoice = form.locator(".mail-template").first
    invoice.locator("summary").first.click()
    example = json.loads(invoice.get_attribute("data-example"))
    preview = invoice.locator(".mail-example")
    expect(preview.locator("strong")).to_have_text(example["subject"])
    expect(preview.locator("p")).to_have_text(example["body"])

    subject = invoice.get_by_label("Subject", exact=True)
    subject.fill("Bill x ready")
    subject.evaluate("el => el.setSelectionRange(5, 6)")
    invoice.get_by_label("Insert field").select_option("{number}")
    expect(subject).to_have_value("Bill {number} ready")
    expect(preview.locator("strong")).to_have_text(f"Bill {example['fields']['number']} ready")
    body = invoice.get_by_role("textbox", name="Message", exact=True)
    body.fill("<strong>Thank you</strong> ")
    invoice.get_by_label("Insert field").select_option("{customer}")
    expect(preview.locator("p")).to_have_text("<strong>Thank you</strong> " + example["fields"]["customer"])
    expect(preview.locator("p strong")).to_have_count(0)
    form.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Changes saved")).to_be_visible()
    expect(form.locator("[data-standard]")).to_have_text(["Custom", "Default", "Default"])
    invoice.locator("summary").first.click()
    invoice.get_by_role("button", name="Use defaults").click()
    expect(subject).to_have_value("")
    expect(body).to_have_value("")
    invoice.get_by_role("button", name="Undo").click()
    expect(subject).to_have_value("Bill {number} ready")
    expect(body).to_have_value("<strong>Thank you</strong> {customer}")
    invoice.get_by_role("button", name="Use defaults").click()
    form.get_by_role("button", name="Save", exact=True).click()
    page.reload()
    expect(form.locator("[data-standard]")).to_have_text(["Default"] * 3)
    assert not smtp.messages


def test_mobile_mailbox_examples_all_languages(workspace, live_url, smtp):
    page = workspace
    page.set_viewport_size({"width": 320, "height": 720})
    connect_mailbox(page, live_url)
    for language, label in [("de", "Feld einfügen"), ("fr", "Insérer un champ"),
                            ("it", "Inserisci campo"), ("en", "Insert field")]:
        page.evaluate("language => api('/api/profile', 'PUT', {language})", language)
        page.reload()
        expect(page.get_by_label(label)).to_have_count(3)
        for section in page.locator(".mail-template").all():
            section.locator("summary").first.click()
            expect(section.locator(".mail-example p")).to_contain_text("Forma Studio")
            assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert not smtp.messages
