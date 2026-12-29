"""An expense starts from the reviewed source, but still needs explicit confirmation."""

import json
import re

import pytest
from playwright.sync_api import expect

from app.extensions import db
from app.models import Membership
from test_backend import app, register  # noqa: F401
from test_expenses import add_receipt, month, post
from test_expenses_browser import workspace  # noqa: F401


def prefill(client, link):
    page = client.get(link)
    assert page.status_code == 200
    config = re.search(r'id="expense-config">(.*?)</script>', page.get_data(as_text=True))
    return json.loads(config[1])["prefill"]


def test_receipt_shortcut_rechecks_revision_and_link_before_booking(app):
    owner = register(app)
    receipt = add_receipt(app)
    rid = receipt["receipt_id"]
    path = f"/expenses?receipt={rid}&version="
    assert prefill(owner, path + "1")["supplier"] == "Studio"
    assert month(owner)["total"] == "0"
    assert owner.get(path + "1&workspace=999").status_code == 409
    assert prefill(register(app, "other@work.test"), path + "1") is None
    updated = owner.put(f"/api/receipts/{rid}", json={"version": 1, "merchant": "Gym"})
    assert updated.status_code == 200
    assert prefill(owner, path + "1") is None
    assert prefill(owner, path + "2")["supplier"] == "Gym"
    assert owner.get("/api/receipts").json["rows"][0]["has_expense"] is False
    receipt["receipt_version"] = 2
    saved = post(owner, **receipt)
    assert prefill(owner, path + "2") is None
    assert owner.get("/api/receipts").json["rows"][0]["has_expense"] is True
    assert owner.delete(f"/api/expenses/{saved['id']}", json=saved).status_code == 200
    assert owner.get("/api/receipts").json["rows"][0]["has_expense"] is False
    archived = owner.put(f"/api/receipts/{rid}", json={"version": 2, "archived": True})
    assert archived.status_code == 200
    assert prefill(owner, path + "3") is None


def test_receipt_shortcut_respects_both_grants(app):
    user = register(app)
    rid = add_receipt(app)["receipt_id"]
    link = f"/expenses?receipt={rid}&version=1"

    def grant(role, permissions):
        with app.app_context():
            member = Membership.query.one()
            member.role, member.permissions = role, permissions
            db.session.commit()

    grant("viewer", None)
    assert b"rc-expense" not in user.get("/receipts").data
    assert user.get(link).status_code == 403
    grant("editor", ["receipts"])
    assert b"rc-expense" not in user.get("/receipts").data
    assert "has_expense" not in user.get("/api/receipts").json["rows"][0]
    assert user.get(link).status_code == 403
    grant("editor", ["expenses"])
    assert prefill(user, link) is None
    grant("editor", ["expenses", "receipts"])
    assert b"rc-expense" in user.get("/receipts").data
    assert prefill(user, link)["id"] == rid


@pytest.mark.parametrize("width", [320, 1366])
def test_receipt_prepare_review_and_save(workspace, live_url, width):
    from weasyprint import HTML

    page = workspace
    page.set_viewport_size({"width": width, "height": 760})
    page.emulate_media(color_scheme="dark" if width == 320 else "light")
    page.goto(live_url + "/receipts", wait_until="domcontentloaded")
    pdf = HTML(string="<p>Alpine Office Supplies<br>12.04.2024<br>Total CHF 234.50<br>MWST CHF 12.50</p>").write_pdf()
    page.locator("[x-ref=upload]").set_input_files({"name": "office.pdf", "mimeType": "application/pdf", "buffer": pdf})
    row = page.locator(".rc-row")
    expect(row).to_contain_text("Alpine Office Supplies")
    original = page.request.get(live_url + "/api/receipts").json()["rows"][0]
    row.click()
    details = page.locator(".rc-review")
    assert details.evaluate("el => el.scrollWidth <= el.clientWidth")
    action = details.get_by_role("button", name="Save and prepare expense")
    action.click()
    editor = page.get_by_role("dialog", name="Add expense")
    expect(editor).to_be_visible(timeout=20_000)
    expect(editor.get_by_label("Total including VAT")).to_have_value("234.5")
    expect(editor.get_by_label("VAT included")).to_have_value("12.5")
    expect(editor.get_by_label("Expense date", exact=True)).to_have_value("2024-04-12")
    expect(editor.get_by_role("combobox", name="Repeat")).to_be_disabled()
    assert "receipt=" not in page.url
    editor.get_by_role("button", name="Cancel").click()
    assert page.request.get(live_url + "/api/receipts").json()["rows"][0] == original
    assert page.request.get(live_url + "/api/expenses?month=2024-04").json()["total"] == "0"
    page.goto(live_url + "/receipts", wait_until="domcontentloaded")
    row.click()
    details.get_by_label("Merchant").fill("Bookshop")
    details.get_by_label("Total", exact=True).fill("231.50")
    action.click()
    expect(editor).to_be_visible(timeout=20_000)
    expect(editor.get_by_label("Supplier")).to_have_value("Bookshop")
    expect(editor.get_by_label("Total including VAT")).to_have_value("231.5")
    editor.get_by_role("button", name="Save expense").click()
    expect(page.locator(".ex-total")).to_contain_text("231.50")
    page.goto(live_url + "/receipts", wait_until="domcontentloaded")
    expect(row.locator(".rc-linked")).to_be_visible()
    row.click()
    expect(details.get_by_text("Edits here won’t change the linked expense.")).to_be_visible()
    expect(action).to_be_hidden()
    details.get_by_role("button", name="Archive", exact=True).click()
    expect(row).to_have_count(0)
    page.locator(".rc-filters button").last.click()
    expect(row).to_have_count(1)
    page.get_by_role("button", name="Export", exact=True).click()
    export = page.locator(".rc-export")
    expect(export.get_by_role("combobox")).to_have_value("archive")
    with page.expect_download() as download:
        export.get_by_role("button", name="Excel", exact=True).click()
    assert download.value.suggested_filename == "receipts_archive.xlsx"
