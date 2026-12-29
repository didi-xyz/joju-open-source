"""Payment reminders are letters, not new sales or edits to an issued invoice."""

import csv
from email import policy
from email.parser import BytesParser
from io import BytesIO, StringIO
from zipfile import ZipFile

import pytest
from pypdf import PdfReader

from app.extensions import db
from app.models import Membership
from test_backend import app, draft, issue, register  # noqa: F401
from test_integrations import BODY, INVOICES, headers, new_key
from test_rendering import check_qr_geometry, scan_qr


def pdf_text(response):
    assert response.mimetype == "application/pdf"
    return "\n".join(page.extract_text() for page in PdfReader(BytesIO(response.data)).pages)


def test_fees_payments_history_and_exports(app):
    c = register(app)
    url, invoice = issue(c)
    path = url + "/reminders"
    original = url[4:] + "/pdf"
    before = pdf_text(c.get(original))
    assert c.get(path).json["history"] == []
    data = {"level": 1, "body": "Hello <Joju>\nOur first reminder.", "fee": "5.50", "version": invoice["version"]}
    response = c.post(path, json=data)
    assert response.status_code == 201, response.text
    entry = response.json["history"][0]
    assert entry["balance"] == "113.60" and response.json["next_level"] == 2
    assert response.json["defaults"][1]["due_date"] > entry["due_date"]
    assert pdf_text(c.get(original)) == before
    assert c.post("/api/preview", json=invoice).json["totals"]["total"] == "108.10"
    first = pdf_text(c.get(entry["pdf_url"]))
    assert c.get(entry["pdf_url"] + "?for_share=1").status_code == 200
    assert "Our first reminder." in first and "113.60" in first and "5.50" in first
    assert c.post(path, json=data).status_code == 409
    assert c.post(path, json=dict(data, level=2)).status_code == 409
    partial = c.post(url + "/payments", json={"amount": "110.00"}).json
    assert c.get(entry["pdf_url"] + "?for_share=1").status_code == 409
    assert partial["totals"]["balance"] == "3.60" and partial["status"] == "partial"
    assert partial["number"] == invoice["number"] and partial["totals"]["invoice_total"] == "108.10"
    assert c.post(path, json={"version": partial["version"], "level": 3}).status_code == 409
    second = c.post(path, json={"version": partial["version"], "level": 2, "fee": "2.40"}).json
    assert second["balance"] == "6.00" and second["fees"] == "7.90"
    final = c.post(path, json={"version": second["version"], "level": 3}).json
    last = final["history"][-1]
    assert last["balance"] == "6.00" and final["next_level"] is None
    assert "Final reminder" in pdf_text(c.get(last["pdf_url"]))
    draft_url = last["pdf_url"].removesuffix("/pdf") + "/email-draft"
    response = c.post(draft_url, json={"email": "mail@example.test"})
    assert response.mimetype == "message/rfc822"
    mail = BytesParser(policy=policy.default).parsebytes(response.data)
    assert mail["X-Unsent"] == "1" and mail["To"] == "mail@example.test"
    assert len(list(mail.iter_attachments())) == 1
    assert c.post(url + "/payments", json={"amount": "6.01"}).status_code == 422
    assert c.post(url + "/payments", json={"amount": "6.00"}).json["status"] == "paid"
    assert c.post(draft_url, json={}).status_code == 409
    assert pdf_text(c.get(entry["pdf_url"])) == first
    assert "116.00" in c.get("/statistics").text
    rows = list(csv.DictReader(StringIO(c.get("/statistics/export.csv").data.decode("utf-8-sig"))))
    assert rows[0]["Reminder fees"] == "7.90" and rows[0]["Paid"] == "116.00"
    with ZipFile(BytesIO(c.get("/statistics/export.zip").data)) as archive:
        assert len(archive.namelist()) == 4 and archive.testzip() is None


def test_unavailable_and_invalid_reminders_and_roles(app):
    c = register(app)
    for kind in ("quote", "invoice"):
        doc = draft(c, kind=kind)
        assert c.post(f'/api/invoices/{doc["id"]}/reminders', json={"level": 1}).status_code == 409
    url, invoice = issue(c)
    path = url + "/reminders"
    data = {"version": invoice["version"], "level": 1}
    for changes in ({"fee": "-1"}, {"fee": "0.001"}, {"fee": "1000000"}, {"level": 4},
                    {"due_date": "2020-01-01"}, {"body": " "}, {"body": "a" * 1601}, {"total": "5"}):
        assert c.post(path, json={**data, **changes}).status_code == 422
    paid = c.post(url + "/payments", json={"amount": "108.10"}).json
    assert c.post(path, json=dict(data, version=paid["version"])).status_code == 409
    second, unpaid = issue(c)
    path = second + "/reminders"
    data["version"] = unpaid["version"]
    pdf = c.post(path, json=data).json["history"][0]["pdf_url"]
    assert c.get(pdf.replace(second, url)).status_code == 404
    other = register(app, "other@example.test")
    assert other.get(pdf).status_code == other.get(path).status_code == other.post(path, json=data).status_code == 404
    with app.app_context():
        Membership.query.order_by(Membership.user_id).first().role = "viewer"
        db.session.commit()
    assert c.post(path, json=data).status_code == 403
    assert c.get(pdf).status_code == 200


@pytest.mark.parametrize(("language", "title"), [
    ("de", "1. Mahnung"), ("it", "Primo sollecito"), ("fr", "1er rappel"), ("en", "First reminder"),
])
def test_api_reminders_and_replays(app, language, title):
    owner = register(app)
    secret, _ = new_key(owner, True)
    limited, _ = new_key(owner)
    c = app.test_client()
    doc = c.post(INVOICES, json=dict(BODY, issue=True, language=language), headers=headers(secret)).json
    url = doc["reminders_url"]
    assert c.get(url).status_code == 401
    assert c.get(url, headers=headers(limited)).status_code == 404
    assert c.post(url, headers=headers(limited), json={"level": 1}).status_code == 403
    data = {"level": 1, "fee": "10.00", "version": doc["version"]}
    auth = headers(secret, "reminder1")
    response = c.post(url, headers=auth, json=data)
    assert response.status_code == 201, response.text
    saved = response.json
    assert saved["title"] == title and saved["balance"] == "269.44"
    assert saved["pdf_url"].startswith(url + "/")
    assert c.get(saved["pdf_url"], headers=headers(limited)).status_code == 404
    assert title in pdf_text(c.get(saved["pdf_url"], headers=auth))
    assert c.post(url, headers=auth, json=dict(data, fee="1")).status_code == 409
    result = c.post(url, headers=auth, json=data)
    assert result.status_code == 200 and result.json == saved
    assert c.get(url, headers=auth).json["history"] == [saved]
    assert c.get(url.removesuffix("/reminders"), headers=auth).json["totals"]["reminder_fees"] == "10.00"


@pytest.mark.parametrize("account,kind,customer_details", [
    ("CH9300762011623852957", "SCOR", {"address": "Testweg 6", "postal_code": "3011", "city": "Bern", "country": "CH"}),
    ("CH4431999123000889012", "QRR", {}),
])
def test_swiss_reminder_payment_part_shows_new_balance(app, account, kind, customer_details):
    c = register(app)
    doc = draft(c)
    url = f'/api/invoices/{doc["id"]}'
    address = {"address": "Dorfstrasse 42", "postal_code": "8001", "city": "Zürich", "country": "CH"}
    saved = c.put(url, json={
        "version": doc["version"], "customer": {"name": "Kunde AG", **customer_details},
        "business": {**doc["business"], **address, "iban": account},
        "payment_reference": {"value": "spoofed"}, "reference": "PO-42",
        "language": "en", "branding": {**doc["branding"], "swiss_qr": True},
        "items": [{"name": "Design", "price": "100", "tax": "0"}],
    }).json
    issued = c.post(url + "/issue", json={"version": saved["version"]})
    assert issued.status_code == 200, issued.text
    ref = issued.json["payment_reference"]
    assert ref == saved["payment_reference"] and ref["type"] == kind and ref["number"] == doc["number"]
    original = c.get(url[4:] + "/pdf")
    original_text = pdf_text(original)
    assert "PO-42" in original_text and "Payment reference" in original_text
    assert original_text.count("Kunde AG") == 1
    assert "".join(original_text.split()).count(ref["value"]) == 3
    before = scan_qr(original.data)
    assert before[3] == account and before[18:20] == ["100.00", "CHF"]
    assert before[20:27] == [""] * 7
    assert before[27:] == [kind, ref["value"], doc["number"], "EPD"]
    duplicate = c.post(url + "/duplicate", json={}).json
    assert duplicate["payment_reference"]["value"] != ref["value"]
    assert duplicate["payment_reference"]["number"] == duplicate["number"]
    partial = c.post(url + "/payments", json={"amount": "20"}).json
    letter = c.post(url + "/reminders", json={"version": partial["version"], "level": 1, "fee": "5.50"})
    assert letter.status_code == 201, letter.text
    pdf = c.get(letter.json["history"][0]["pdf_url"])
    reminder_text = pdf_text(pdf)
    assert reminder_text.count("85.50") == 3 and reminder_text.count("Kunde AG") == 1
    assert reminder_text.count("Payable by (name/address)") == 2
    check_qr_geometry(pdf.data)
    after = scan_qr(pdf.data)
    assert after[20:27] == [""] * 7
    assert after[18] == "85.50" and after[27:] == before[27:]
    assert c.get(url).json["payment_reference"] == ref
