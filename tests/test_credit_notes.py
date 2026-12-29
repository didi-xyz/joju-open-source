"""Partial credit, VAT, net collections, audit, tenancy and the UI."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest
from pypdf import PdfReader
from playwright.sync_api import expect

from app.business_report import business_data
from app.extensions import db
from app.finance import calculate, credit_shares, split_taxes
from app.i18n import business_today
from app.models import AuditEvent, CreditNote, Invoice, Membership, Payment, Refund
from app.services import get_profile
from test_backend import app, issue, register  # noqa: F401
from test_management import workspace  # noqa: F401
from test_reports import csv_rows
from test_workspace_api import PREFIX, permit


def _post(c, path, data, status=201, **kwargs):
    result = c.post(path, json=data, **kwargs)
    assert result.status_code == status, (result.status_code, result.json)
    return result.json


def test_credit_partial_and_full_with_vat_reports_and_original(app):
    c = register(app)
    path, doc = issue(c)
    base = path + "/credit-notes"
    full = c.get(base).json
    assert full["available"] == [dict(position=1, name="Editing", amount="108.10")]
    body = dict(reason="Returned 10%", version=doc["version"], lines=[dict(position=1, amount="10.81")])
    sample = _post(c, base + "/preview", body, 200)
    assert sample["tax"] == "0.81" and sample["amount"] == "10.81" and sample["net"] == "10.00"
    assert sample["balance"] == "97.29" and sample["refundable"] == "0.00"
    assert full == c.get(base).json
    note = _post(c, base, body)
    assert note == {**sample, "id": note["id"], "version": doc["version"] + 1}
    assert note["invoice_number"] == doc["number"]
    pdf_url = f"/api/credit-notes/{note['id']}/pdf"
    pdf = c.get(pdf_url)
    assert pdf.data.startswith(b"%PDF") and "no-store" in pdf.headers["Cache-Control"]
    page = PdfReader(BytesIO(pdf.data)).pages[0].extract_text()
    for value in (doc["number"], note["number"], body["reason"], "8.1%", "10.81", "97.29", "0.81"):
        assert value in page
    _post(c, base, body, 409)
    _post(c, path + "/cancel", dict(reason="cancel"), 409)
    _post(c, path + "/revise", dict(reason="revise"), 409)
    _post(c, path + "/payments", dict(amount="100"), 422)
    assert c.get(base).json["available"][0]["amount"] == "97.29"
    fresh = c.get(path).json
    assert fresh["totals"]["invoice_total"] == "108.10" and fresh["totals"]["credited"] == "10.81"
    assert fresh["totals"]["total"] == fresh["totals"]["balance"] == "97.29"
    assert fresh["history"][0]["action"] == "credit_note_issued"
    with c:
        c.get(path)
        today = business_today()
        report = business_data(today, today, "CHF", get_profile())
        assert report["income"].gross == Decimal("97.29") and report["income"].net == 90
        assert report["taxes"][0][-1] == Decimal("7.29")
    final = _post(c, base, dict(version=note["version"], reason="Return remainder"))
    assert final["tax"] == "7.29" and final["balance"] == final["refundable"] == "0.00"
    assert final["number"] != note["number"] and not c.get(base).json["available"]
    _post(c, base, dict(version=final["version"], reason="Overcredit"), 409)
    row, = csv_rows(c)
    assert row["Invoice amount"] == row["Credit notes"] == "108.10"
    assert row["Total"] == row["Balance"] == "0.00"
    with ZipFile(BytesIO(c.get("/statistics/export.zip").data)) as archive:
        assert len([x for x in archive.namelist() if x.startswith("credit-notes/")]) == 2
    with app.app_context():
        assert db.session.get(Invoice, doc["id"]).total == Decimal("108.10")
        assert AuditEvent.query.filter_by(action="credit_note_issued").count() == 2
        assert Payment.query.count() == 0


def test_refund_excess_only_no_double_count_or_payment_reversal(app):
    c = register(app)
    path, doc = issue(c)
    saved = _post(c, path + "/payments", dict(amount="100"), 200)
    original = saved["payments"][0]["id"]
    note = _post(c, path + "/credit-notes", dict(version=saved["version"], reason="Defect",
                                                 lines=[dict(position=1, amount="20")]))
    assert note["refundable"] == "11.90" and note["balance"] == "0.00"
    payout = dict(version=note["version"], method="Card", reference="PSP-17", amount="11.91")
    _post(c, path + "/refunds", payout, 422)
    _post(c, path + "/refunds", dict(payout, amount="10", reference=""), 422)
    refund = _post(c, path + "/refunds", dict(payout, amount="4.90"))
    assert refund["refundable"] == "7.00"
    _post(c, path + f"/payments/{original}/correct", dict(version=refund["version"], reason="Error"), 409)
    adjusted = c.get(path).json
    assert adjusted["totals"]["balance"] == "0.00" and adjusted["totals"]["paid"] == "95.10"
    assert adjusted["payments"][0]["amount"] == "100.00" and not adjusted["correctable_payment_ids"]
    assert adjusted["history"][0]["action"] == "refund_recorded"
    assert b"Refund due" in c.get("/statistics").data
    final = _post(c, path + "/refunds", dict(payout, version=refund["version"], amount="7.00"))
    assert final["refundable"] == "0.00"
    led = c.get(path + "/credit-notes").json
    assert led["refunds"] == [refund, final] and led["refunded"] == "11.90"
    assert led["credit_notes"] == [note] and led["credited"] == "20.00"
    _post(c, path + "/refunds", dict(payout, version=final["version"], amount="0.01"), 422)
    with c:
        c.get(path)
        assert Refund.query.count() == 2
        report = business_data(business_today(), business_today(), "CHF", get_profile())
        assert report["income"].gross == Decimal("88.10")
        assert AuditEvent.query.filter_by(action="refund_recorded").count() == 2
    row, = csv_rows(c)
    assert row["Paid"] == row["Total"] == "88.10" and row["Refunded"] == "11.90"


def test_invalid_lines_and_immutable_reminders(app):
    c = register(app)
    path, doc = issue(c)
    base = path + "/credit-notes"
    data = dict(reason="Repair", version=doc["version"])
    for bad in (dict(reason=" "), dict(lines=[]), dict(lines=[dict(position=1, amount="108.11")]),
                dict(lines=[dict(position=1, amount="1.0001")]), dict(lines=[dict(position=True, amount=1)]),
                dict(lines=[dict(position=1, amount="1", tax="0")]), dict(lines=[dict(position=0, amount="5")]),
                dict(currency="EUR"), dict(amount="10"), dict(date=(business_today() + timedelta(days=1)).isoformat())):
        _post(c, base, {**data, **bad}, 422)
    _post(c, path + "/reminders", dict(version=doc["version"], fee="5", level=1), 201)
    first = c.get(path + "/reminders").json
    note = _post(c, base, dict(data, version=first["version"], lines=[dict(position=1, amount="10.81")]))
    assert first["history"][0]["balance"] == "113.10" and note["balance"] == "102.29"
    _post(c, path + "/reminders", dict(version=note["version"], level=2), 201)
    reminders = c.get(path + "/reminders").json
    assert reminders["history"][0] == first["history"][0]
    assert reminders["history"][1]["balance"] == "102.29"
    assert reminders["history"][1]["credited"] == "10.81"
    assert c.get(reminders["history"][1]["pdf_url"]).data.startswith(b"%PDF")
    full = _post(c, base, dict(data, version=reminders["version"]))
    assert full["balance"] == "5.00"
    _post(c, path + "/payments", dict(amount="5"), 200)
    with app.app_context():
        invoice = db.session.get(Invoice, doc["id"])
        assert invoice.balance == invoice.paid == 0 and invoice.fees_paid == 5


def test_workspace_replays_and_isolation(app):
    owner, other = register(app), register(app, "another@example.test")
    path, doc = issue(owner)
    base = path + "/credit-notes"
    remote = PREFIX + path[4:]
    auth, _ = permit(owner)
    payment = _post(other, remote + "/payments", dict(amount="100"), 200, headers=auth)
    data = dict(reason="Return", version=payment["version"])
    assert other.get(base).status_code == 404
    _post(other, base, data, 404)
    _post(other, remote + "/credit-notes/preview", data, 200, headers=auth)
    issued = _post(other, remote + "/credit-notes", data, headers=auth)
    assert issued["refundable"] == "100.00"
    pdf = f"/credit-notes/{issued['id']}/pdf"
    assert other.get("/api" + pdf).status_code == 404
    assert other.get(PREFIX + pdf, headers=auth).data.startswith(b"%PDF")
    refund = dict(version=issued["version"], amount="3.50", method="Cash", reference="Slip 3")
    recorded = _post(other, remote + "/refunds", refund, headers=auth)
    assert _post(other, remote + "/refunds", refund, 200, headers=auth) == recorded
    assert _post(other, remote + "/credit-notes", data, 200, headers=auth) == issued
    _post(other, remote + "/credit-notes", dict(data, reason="Conflict"), 409, headers=auth)
    _post(other, remote + "/refunds", dict(refund, amount="4"), 409, headers=auth)
    with app.app_context():
        assert CreditNote.query.count() == Refund.query.count() == 1
        oid = db.session.get(Invoice, doc["id"]).organization_id
        editor = Membership.query.filter_by(organization_id=oid).one()
        editor.role, editor.permissions = "editor", ["invoices"]
        db.session.commit()
    assert owner.get(base).status_code == 403
    assert owner.get("/api" + pdf).status_code == 403
    with app.app_context():
        Membership.query.filter_by(organization_id=oid).one().permissions = ["invoices", "payments"]
        db.session.commit()
    assert owner.get(base).status_code == 200
    _post(owner, base, data, 403)
    _post(owner, path + "/refunds", refund, 403)


def test_concurrent_same_version_credits(app):
    owner = register(app)
    path, doc = issue(owner)
    auth, _ = permit(owner)
    base = PREFIX + path[4:] + "/credit-notes"

    def write(index):
        headers = {**auth, "Idempotency-Key": str(index)}
        return app.test_client().post(base, headers=headers, json=dict(
            reason="Damage", version=doc["version"], lines=[dict(position=1, amount="100")])).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(write, (1, 2))) == [201, 409]
    with app.app_context():
        assert CreditNote.query.count() == 1


@pytest.mark.parametrize("currency", ["JPY", "CHF", "KWD"])
@pytest.mark.parametrize("inclusive", [False, True])
def test_credit_shares_rounding_named_tax_residuals(currency, inclusive):
    vat = dict(name="VAT", rate="8.1")
    data = dict(currency=currency, tax_inclusive=inclusive, discount="12.125", shipping="4", items=[
        dict(price="13.51", discount="10", quantity="4", taxes=[vat, dict(name="City", rate="3")]),
        dict(price="17.03", quantity="2", taxes=[vat]), dict(price="22.81", tax="2.6"),
        dict(price="12.89", quantity="1.13", taxes=[vat, dict(name="City", rate="3")]),
    ])
    shares = credit_shares(data)
    totals = calculate(data)
    assert shares[5] == (4, {})
    assert sum(amount for amount, _ in shares.values()) == Decimal(totals["total"])
    for tax in totals["taxes"]:
        key = (Decimal(tax["rate"]), tax.get("name", ""))
        assert sum(taxes.get(key, 0) for _, taxes in shares.values()) == Decimal(tax["amount"])
    for gross, taxes in shares.values():
        first = split_taxes(gross, taxes, Decimal("1"))
        last = split_taxes(gross, taxes, gross)
        assert last == taxes and sum(first.values()) <= Decimal(1)
        assert all(0 <= first[key] <= last[key] for key in taxes)


def test_sandbox_credits_and_refunds(app):
    c = app.test_client()
    session = _post(c, "/api/sandbox/sessions", {})
    path = "/api/sandbox/workspace/v1/invoices/1"
    auth = dict(Authorization="Bearer " + session["token"])
    if c.get(path, headers=auth).json["state"] == "draft":
        _post(c, path + "/issue", dict(version=c.get(path, headers=auth).json["version"]), 200, headers=auth)
    payment = _post(c, path + "/payments", dict(amount="10"), 200, headers=auth)
    credit = _post(c, path + "/credit-notes", dict(version=payment["version"], reason="Return"), headers=auth)
    note = c.get(f"/api/sandbox/workspace/v1/credit-notes/{credit['id']}/pdf", headers=auth)
    assert note.data.startswith(b"%PDF")
    _post(c, path + "/refunds", dict(version=credit["version"], amount="10", method="Cash", reference="R1"),
          headers=auth)
    assert c.get(path + "/credit-notes", headers=auth).json["refunded"] == "10.00"
    with app.app_context():
        assert Invoice.query.count() == CreditNote.query.count() == Refund.query.count() == 0


@pytest.mark.parametrize("width", [390, 1440])
def test_credit_and_refund_in_browser(workspace, live_url, width):
    page = workspace
    page.set_viewport_size({"width": width, "height": 880})
    page.goto(live_url + "/invoices/1")
    page.get_by_role("button", name="Create credit note").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Credit amount").select_option("partial")
    dialog.get_by_placeholder("0", exact=True).first.fill("10,81")
    dialog.get_by_label("Reason").fill("Damaged packaging")
    dialog.get_by_role("button", name="Review credit").click()
    expect(dialog).to_contain_text("CHF 10.81")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="Issue credit note").click()
    expect(page.get_by_role("link", name="CN-INV-1041-01 · PDF")).to_be_visible()
    page.get_by_role("button", name="Record refund").click()
    expect(dialog.get_by_label("Amount")).to_have_value("10.81")
    dialog.get_by_label("Reference").fill("Card 23")
    dialog.get_by_role("button", name="Record refund").click()
    expect(page.locator(".mg-document-summary")).to_contain_text("Refunded")
    expect(page.locator(".mg-document-summary")).to_contain_text("Card 23")
    expect(page.get_by_role("button", name="Record refund")).not_to_be_visible()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
