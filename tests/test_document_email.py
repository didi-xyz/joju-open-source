"""Document copy, localized defaults and user edits never change who receives a message."""

from datetime import date
from email import policy
from email.parser import BytesParser

import pytest

from app.document_email import compose_document, example_message
from app.guest import initial_document
from app.i18n import format_date
from test_backend import app, draft, issue, register  # noqa: F401


@pytest.mark.parametrize("lang,invoice,quote,reminder", [
    ("en", "Invoice", "Quote", "First reminder"),
    ("de", "Rechnung", "Angebot", "1. Mahnung"),
    ("fr", "Facture", "Devis", "1er rappel"),
    ("it", "Fattura", "Preventivo", "Primo sollecito"),
])
def test_localized_examples(lang, invoice, quote, reminder):
    for kind, title in (("invoice", invoice), ("quote", quote), ("reminder", reminder)):
        message = example_message(kind, lang, "Studio AG", "EUR", "yyyy-mm-dd")
        fields = message["fields"]
        assert message["subject"].startswith(f"{title} {fields['number']}")
        assert fields["due"] in message["body"] and date.fromisoformat(fields["due"])
        assert fields["balance"] in message["body"] and fields["balance"].startswith("EUR ")
        assert message["body"].endswith("Studio AG")


def test_dates_balances_and_quote_decision_in_default_copy(monkeypatch):
    monkeypatch.setattr("app.document_email.business_today", lambda: date(2027, 8, 3))
    doc = initial_document("en")
    doc.update(due_date="2027-08-04", totals={"balance": "250", "total": "500"})
    doc["business"]["name"] = "Studio"
    assert "remaining balance of CHF 250.00 is due by 04.08.2027" in compose_document(doc)["body"]
    doc["due_date"] = "2027-08-02"
    assert "due on 02.08.2027. The outstanding balance is CHF 250.00" in compose_document(doc)["body"]
    doc["totals"].update(reminder_fees="10", balance="260")
    assert "including reminder fees, is CHF 260.00" in compose_document(doc)["body"]
    doc["totals"]["balance"] = "0"
    paid = compose_document(doc)["body"]
    assert "no outstanding balance" in paid and "02.08.2027" not in paid
    doc.update(kind="quote", title="Quote")
    assert "expired on 02.08.2027" in compose_document(doc)["body"]
    doc.update(quote_decision="accepted")
    assert "for your records" in compose_document(doc)["body"]


def test_template_values_are_not_expanded_again():
    doc = initial_document("de")
    doc["business"]["name"] = "Atelier {customer}"
    doc["customer"]["name"] = "Team {balance}\r\nBcc: mailbox@example.test"
    template = {"subject": "{customer} · {company}", "body": "{company} / {title} {number}"}
    message = compose_document(doc, template=template)
    assert message["subject"] == "Team {balance} Bcc: mailbox@example.test · Atelier {customer}"
    assert message["body"] == "Atelier {customer} / Rechnung 0001"
    doc.update(state="draft", customer=None, business={"name": ""})
    draft_copy = compose_document(doc)
    assert draft_copy["subject"] == "Entwurf · Rechnung 0001"
    assert "Entwurf zur Prüfung" in draft_copy["body"]


def _draft(client, url, data):
    result = client.post(url, json=data)
    assert result.mimetype == "message/rfc822"
    mail = BytesParser(policy=policy.default).parsebytes(result.data)
    assert mail["X-Unsent"] == "1" and "From" not in mail and "Bcc" not in mail
    assert next(mail.iter_attachments()).get_content_type() == "application/pdf"
    return mail, mail.get_body().get_content().replace("\r\n", "\n").strip()


@pytest.mark.parametrize("kind", ["invoice", "quote", "reminder"])
def test_downloads_keep_edits_and_reject_header_or_size_errors(app, kind):
    client = register(app)
    if kind == "quote":
        quote = draft(client, kind="quote")
        path = f"/api/invoices/{quote['id']}"
        url = path + "/email-draft"
    else:
        path, issued = issue(client)
        url = path + "/email-draft"
        if kind == "reminder":
            row = client.post(path + "/reminders", json={
                "version": issued["version"], "level": 1, "body": "Notes {unchanged}", "fee": "3.25",
            }).json["history"][0]
            url = row["pdf_url"].removesuffix("/pdf") + "/email-draft"
            _, body = _draft(client, url, {})
            assert "CHF 111.35" in body and format_date(row["due_date"]) in body
            assert "Notes {unchanged}" in body
    before = client.get(path).json
    data = {"email": "bookkeeping@example.test", "version": before["version"],
            "subject": "Rechnung Zürich", "body": "Guten Tag\n\n{number} bleibt unverändert."}
    for bad in ({"subject": "Hi\r\nBcc: a@example.test"}, {"subject": "x" * 241}, {"subject": None},
                {"body": " "}, {"body": "x" * 6001}, {"body": []}):
        assert client.post(url, json={**data, **bad}).status_code == 422
    mail, body = _draft(client, url, data)
    assert mail["To"] == data["email"] and mail["Subject"] == data["subject"]
    assert body == data["body"]
    assert client.get(path).json == before


def test_guest_uses_calculated_amounts_and_never_accepts_arbitrary_mail_text(app):
    doc = initial_document("de")
    doc["business"]["name"] = "Muster"
    doc["customer"].update(name="Kunde", email="billing@example.test")
    doc["items"][0].update(name="Service", price="125.50", quantity="2", tax="0")
    doc.update(subject="ignored", body="ignored", totals={"balance": "5.00"})
    mail, body = _draft(app.test_client(), "/free/email-draft", doc)
    assert mail["Subject"] == "Rechnung 0001 · Muster"
    assert "CHF 251.00" in body and format_date(doc["due_date"]) in body
    assert "ignored" not in body and "Entwurf" not in body
