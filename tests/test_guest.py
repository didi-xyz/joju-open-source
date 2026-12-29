"""The free editor can render without an account, database schema, or uploaded files."""

from base64 import b64encode
from io import BytesIO
import json
import re

from PIL import Image
from pypdf import PdfReader
import pytest
from sqlalchemy import event

from app import create_app
from app.extensions import db
from app.guest import initial_document
from app.presence import public_views
from test_rendering import scan_qr


@pytest.fixture
def guest_client():
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "guest-test",
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False,
    })
    # Any SQL query, including a user lookup or an attempted draft save, must fail.
    def forbid_sql(*args):
        pytest.fail("Free invoices must never access the database")

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", forbid_sql)
    return app.test_client()


@pytest.fixture
def invoice():
    data = initial_document("en")
    data["business"].update(name="Sana Studio", email="sana@example.test")
    data["customer"].update(name="Fischer AG", email="bill@example.test")
    data["items"][0].update(name="Design", price="115.00", quantity="2", tax="8.1", unit="hours")
    data.update(issue_date="2026-12-14", due_date="2027-01-13")
    return data


def test_guest_email_includes_matching_swiss_reference_without_storage(guest_client, invoice):
    from email import policy
    from email.parser import BytesParser

    address = {"address": "Dorfplatz 1", "postal_code": "8001", "city": "Zürich", "country": "CH"}
    invoice["business"].update(address, iban="CH9300762011623852957")
    invoice["customer"].update(address)
    invoice["branding"]["swiss_qr"] = True
    invoice.update(currency="EUR", number="INV-0042", payment_reference={"value": "spoofed"})
    preview = guest_client.post("/free/preview", json=invoice).json
    assert preview["html"].count("RF97 INV0 042") == 3
    response = guest_client.post("/free/email-draft", json=invoice)
    assert response.mimetype == "message/rfc822"
    msg = BytesParser(policy=policy.default).parsebytes(response.data)
    assert msg["X-Unsent"] == "1" and msg["To"] == "bill@example.test"
    attachment, = msg.iter_attachments()
    content = attachment.get_payload(decode=True)
    pdf = PdfReader(BytesIO(content))
    assert "RF97 INV0 042" in pdf.pages[-1].extract_text()
    lines = scan_qr(content)
    assert lines[20:27] == [""] * 7
    assert lines[27:] == ["SCOR", "RF97INV0042", invoice["number"], "EPD"]
    invoice["business"]["iban"] = "CH4431999123000889012"
    assert guest_client.post("/free/email-draft", json=invoice).status_code == 422
    with guest_client.application.app_context():
        actions = public_views()["actions"]
        assert actions["draft"]["today"] == 1
        assert actions["pdf"]["today"] == 0  # The draft's attachment is not another export.


def test_defaults_are_new_for_each_visitor():
    previous = initial_document("de")
    previous["items"][0]["name"] = "Confidential"
    previous["customer"]["name"] = "Private"
    previous["branding"]["accent"] = "#cdcdcd"
    for lang, title in (("en", "Invoice"), ("de", "Rechnung"), ("fr", "Facture"), ("it", "Fattura")):
        doc = initial_document(lang)
        assert doc["title"] == title and doc["date_format"] == "dd.mm.yyyy"
        assert doc["customer"]["name"] == doc["items"][0]["name"] == ""
        assert doc["branding"]["template"] == "swiss" and doc["branding"]["accent"] == "#086353"
        assert doc["totals"]["total"] == "0.00"


@pytest.mark.parametrize("url", ["/", "/free", "/free?lang=fr"])
def test_guest_get_has_no_database_dependency(guest_client, url):
    if url.startswith("/free"):
        with guest_client.session_transaction() as session:
            session["_user_id"] = "42"
            session["organization_id"] = 7
    page = guest_client.get(url, follow_redirects=True)
    assert page.status_code == 200
    if url == "/":
        assert b'"/free?lang=de"' in page.data and b'"/api-docs?lang=de"' in page.data
        assert b'editor-data' not in page.data
        return
    payload = re.search(r'id="editor-data">(.+?)</script>', page.get_data(as_text=True), re.S)
    boot = json.loads(payload.group(1))
    assert boot["guest"] is True and boot["user"] is None
    assert boot["invoice"]["business"]["name"] == boot["invoice"]["customer"]["name"] == ""
    if url.endswith("lang=fr"):
        assert boot["invoice"]["title"] == "Facture"


def test_anonymous_preview_and_download_use_only_supplied_data(guest_client, invoice):
    invoice.update(totals={"total": "0.01"}, status="paid", number="TZ-502")
    invoice["notes"] = '<script>alert("unsafe")</script>'
    preview = guest_client.post("/free/preview", json=invoice)
    assert preview.status_code == 200
    assert preview.json["totals"]["total"] == "248.63"
    assert "&lt;script&gt;" in preview.json["html"]
    assert "14.12.2026" in preview.json["html"]
    assert "Set-Cookie" not in preview.headers
    response = guest_client.post("/free/pdf", json=invoice)
    assert response.mimetype == "application/pdf"
    assert "TZ-502.pdf" in response.headers["Content-Disposition"]
    assert "no-store" in response.headers["Cache-Control"]
    assert "Set-Cookie" not in response.headers
    pages = PdfReader(BytesIO(response.data)).pages
    assert len(pages) == 1
    printed = pages[0].extract_text()
    assert "Sana Studio" in printed and "Fischer AG" in printed and "248.63" in printed
    assert "Paid" not in printed
    with guest_client.application.app_context():
        views = public_views()
        assert views["actions"]["pdf"]["today"] == 1
        assert views["today"] == 0  # No page signal from these API calls.
        totals, = guest_client.application.extensions["joju_presence"].daily.values()
        assert dict(totals) == {"action:pdf": 1, "usage_version": 1}


def test_public_exports_respect_privacy_signals_and_skip_head(guest_client, invoice):
    assert guest_client.post("/free/pdf", json=invoice, headers={"DNT": "1"}).status_code == 200
    assert guest_client.post("/free/email-draft", json=invoice, headers={"Sec-GPC": "1"}).status_code == 200
    sample = "/qr-invoice/example.pdf?lang=de"
    assert guest_client.head(sample).status_code == 200
    assert not guest_client.application.extensions["joju_presence"].daily
    assert guest_client.get(sample).mimetype == "application/pdf"
    with guest_client.application.app_context():
        assert public_views()["actions"]["qr"]["today"] == 1


def test_signed_in_preview_and_pdf_never_load_account(guest_client, invoice):
    # A legitimate account session would normally trigger Flask-Login's context processor.
    with guest_client.session_transaction() as session:
        session["_user_id"] = "42"
        session["organization_id"] = 7
    invoice["branding"].update(show_email=False, show_tax=False, show_unit=False,
                                logo_width=23, logo_position="right")
    invoice.update(language="de", date_format="yyyy-mm-dd")
    markup = guest_client.post("/free/preview", json=invoice).json["html"]
    # A saved right-side logo preference must not move an unbranded sender.
    assert "doc-logo-left" in markup and "2026-12-14" in markup
    assert '<div class="doc-business-name">Sana Studio</div>' in markup
    assert "hours" not in markup and "example.test" not in markup
    assert "8.1%" in markup  # The tax summary still accounts for all taxes.
    assert guest_client.post("/free/pdf", json=invoice).status_code == 200
    with guest_client.session_transaction() as session:
        assert "Fischer AG" not in str(dict(session))
        assert session["organization_id"] == 7


@pytest.mark.parametrize("kind", ["png", "jpeg"])
def test_logo_is_decoded_and_reencoded_in_memory(guest_client, invoice, kind):
    image = BytesIO()
    Image.new("RGB", (100, 80), color="green").save(image, kind)
    invoice["business"]["logo"] = f"data:image/{kind};base64," + b64encode(image.getvalue()).decode()
    invoice["branding"].update(logo_width=28, logo_position="above")
    response = guest_client.post("/free/preview", json=invoice)
    assert response.status_code == 200
    markup = response.json["html"]
    assert "data:image/png;base64," in markup and "width:28mm" in markup and "doc-logo-above" in markup
    assert markup.count('<div class="doc-business-name">Sana Studio</div>') == 1
    assert markup.index("data:image/png;base64,") < markup.index("doc-business-name") < markup.index("doc-contact")


def test_rejects_account_assets_ids_and_nonimages(guest_client, invoice):
    invalid = [
        dict(invoice, id=12), dict(invoice, organization_id=4),
        dict(invoice, customer={"id": 1}), dict(invoice, items=[{"product_id": 2}]),
        dict(invoice, attachments=[{"id": 3}]), dict(invoice, payments=[{"amount": "50"}]),
        dict(invoice, branding={"accent": "url(http://invalid)"}),
        dict(invoice, branding={"logo_width": 500}),
    ]
    for logo in ("/api/logos/1", "/static/forma.png", "file:///etc/passwd", "https://example.invalid/logo",
                 "data:image/png;base64,invalid", "data:image/svg+xml;base64,PHN2Zy8+"):
        invalid.append(dict(invoice, business=dict(invoice["business"], logo=logo)))
    for data in invalid:
        for path in ("/free/preview", "/free/pdf"):
            result = guest_client.post(path, json=data)
            assert result.status_code == 422 and result.json["error"]


def test_incomplete_documents_can_preview_but_not_download(guest_client, invoice):
    blank = initial_document("fr")
    assert guest_client.post("/free/preview", json=blank).status_code == 200
    assert "numéro de facture" in guest_client.post("/free/pdf", json=blank).json["error"]
    for bad in (dict(invoice, items=[]), dict(invoice, items=[{"name": "X", "quantity": "0"}]),
                dict(invoice, due_date="2025-12-14"), dict(invoice, discount="500", discount_type="fixed")):
        assert guest_client.post("/free/pdf", json=bad).status_code == 422
    with guest_client.application.app_context():
        assert public_views()["actions"]["pdf"]["today"] == 0


@pytest.mark.parametrize("language,part,receipt,blank_payer", [
    ("de", "Zahlteil", "Empfangsschein", "Zahlbar durch (Name/Adresse)"),
    ("fr", "Section paiement", "Récépissé", "Payable par (nom/adresse)"),
    ("it", "Sezione pagamento", "Ricevuta", "Pagabile da (nome/indirizzo)"),
])
def test_swiss_payment_section_and_localized_headings(guest_client, invoice, language, part, receipt, blank_payer):
    invoice["language"] = language
    invoice["branding"]["swiss_qr"] = True
    invoice["business"].update(iban="CH5800791123000889012", postal_code="8005", city="Zürich")
    preview = guest_client.post("/free/preview", json=invoice).json
    assert not preview["warning"] and part in preview["html"] and receipt in preview["html"]
    assert "CH58 0079 1123 0008 8901 2" in preview["html"]
    assert preview["html"].count(blank_payer) == 2
    assert preview["html"].count(invoice["customer"]["name"]) == 1
    assert guest_client.post("/free/pdf", json=invoice).mimetype == "application/pdf"
    assert guest_client.post("/free/pdf", json=dict(invoice, customer={"name": ""})).status_code == 422
    invoice["business"]["iban"] = ""
    assert guest_client.post("/free/preview", json=invoice).json["warning"]
    assert guest_client.post("/free/pdf", json=invoice).status_code == 422


def test_guest_post_routes_have_csrf_protection(invoice):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False})
    client = app.test_client()
    for endpoint in ("/free/preview", "/free/pdf"):
        assert client.post(endpoint, json=invoice).status_code == 400
    html = client.get("/free", follow_redirects=True).get_data(as_text=True)
    csrf = re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)
    assert client.post("/free/preview", json=invoice, headers={"X-CSRFToken": csrf}).status_code == 200
