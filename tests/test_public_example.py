"""Public example invoices work without a session, a schema, or stored customer data."""

from flask import g
import pytest
from sqlalchemy import event
from stdnum.ch import esr

from app import create_app
from app.extensions import db
from app.public_example import sample_qr_invoice
from app.rendering import preview_html, render_pdf
from test_rendering import check_qr_geometry, read_pdf, scan_qr


@pytest.mark.parametrize("lang, headings, item, notice", [
    ("en", ("Receipt", "Payment part"), "Product photography", "Demo · Do not pay"),
    ("de", ("Empfangsschein", "Zahlteil"), "Produktfotografie", "Demo · Nicht bezahlen"),
    ("fr", ("Récépissé", "Section paiement"), "Retouche photo", "Démo · Ne pas payer"),
    ("it", ("Ricevuta", "Sezione pagamento"), "Fotoritocco", "Demo · Non pagare"),
])
def test_localized_public_example(lang, headings, item, notice):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False})
    document = sample_qr_invoice(lang)
    totals = document["totals"]
    assert totals["lines"] == ["560.00", "240.00"]
    assert (totals["subtotal"], totals["tax"], totals["total"]) == ("800.00", "64.80", "864.80")
    reference = document["payment_reference"]
    assert reference["type"] == "QRR" and esr.is_valid(reference["value"])
    with app.app_context():
        @event.listens_for(db.engine, "before_cursor_execute")
        def forbid_sql(*_args):
            pytest.fail("Rendering a public sample must not access the database")

        g.public_demo = True
        html = preview_html(document)
        pdf = render_pdf(document)
    page, = read_pdf(pdf)
    text = page.extract_text()
    for fact in (item, notice, document["payment_instructions"], document["number"]):
        assert fact in text and fact in html
    check_qr_geometry(pdf, headings=headings)
    payment = scan_qr(pdf)
    assert payment[3] == "CH4431999123000889012"
    assert payment[18:20] == ["864.80", "CHF"]
    assert payment[20:27] == [""] * 7
    assert payment[27:] == ["QRR", reference["value"], f"{notice} · {document['number']}", "EPD"]


def test_sample_does_not_share_mutable_fields():
    original = sample_qr_invoice("fr")
    edited = sample_qr_invoice("fr")
    edited["business"]["name"] = "Someone else"
    edited["items"][0]["taxes"][0]["rate"] = "0"
    assert sample_qr_invoice("fr") == original
