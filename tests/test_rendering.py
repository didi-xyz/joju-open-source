"""End-to-end document tests with actual WeasyPrint output and a disposable DB."""

from io import BytesIO

from pypdf import PdfReader
from pypdfium2 import PdfDocument, raw
import pytest
import zxingcpp

from app import create_app
from app.extensions import db
from app.finance import calculate
from app.rendering import render_pdf, validate_document
from app.swiss import payment_slip


@pytest.fixture(scope="module")
def pdf_client():
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False, "DEMO_MODE": True,
    })
    with app.app_context():
        db.create_all()
        result = app.test_cli_runner().invoke(args=["seed-demo"])
        assert result.exit_code == 0, result.exception
    client = app.test_client()
    assert client.post("/login", data={"demo": "1"}).status_code == 302
    return client


@pytest.fixture
def draft(pdf_client):
    rows = pdf_client.get("/api/invoices").get_json()
    row = next(row for row in rows if row["number"] == "INV-1048")
    return pdf_client.get(f"/api/invoices/{row['id']}").get_json()


def read_pdf(content):
    assert content.startswith(b"%PDF-")
    return PdfReader(BytesIO(content)).pages


def test_preview_and_pdf_share_facts(pdf_client, draft):
    draft["totals"]["total"] = "0.01"
    preview = pdf_client.post("/api/preview", json=draft).get_json()
    assert preview["totals"]["total"] == calculate(draft)["total"]
    response = pdf_client.get(f"/invoices/{draft['id']}/pdf?inline=1")
    assert response.mimetype == "application/pdf"
    assert response.headers["Content-Disposition"].startswith("inline")
    pages = read_pdf(response.data)
    assert len(pages) == 1
    assert float(pages[0].mediabox.width) == pytest.approx(595.28, abs=0.1)
    text = pages[0].extract_text()
    for value in [draft["number"], draft["business"]["name"], draft["customer"]["name"],
                  draft["items"][0]["name"], "Zürich"]:
        assert value in text and value in preview["html"]


def test_preview_rejects_external_assets_and_escapes_text(pdf_client, draft):
    draft["notes"] = '<img src="https://example.invalid/x">'
    result = pdf_client.post("/api/preview", json=draft).get_json()
    assert "&lt;img" in result["html"] and draft["notes"] not in result["html"]
    for url in ("file:///etc/passwd", "https://example.invalid/test.png", "data:text/html,unsafe"):
        draft["business"]["logo"] = url
        assert pdf_client.post("/api/preview", json=draft).status_code == 422


def test_receipt_is_a_separate_document(pdf_client):
    payment = pdf_client.get("/api/payments").get_json()[0]
    response = pdf_client.get(f"/payments/{payment['id']}/receipt")
    text = read_pdf(response.data)[0].extract_text()
    assert "Receipt" in text and "Payment received" in text
    assert payment["number"] in text and payment["customer_name"] in text
    assert payment["amount"] in text.replace(",", "")
    assert "IBAN" not in text


def test_letter_german_and_custom_branding(pdf_client, draft):
    draft.update(language="de", title="Rechnung", issue_date="2026-03-12")
    draft["branding"].update(template="classic", paper="Letter", font="serif",
                             show_payment=False, show_description=False, footer="Vielen Dank")
    with pdf_client.application.test_request_context():
        pages = read_pdf(render_pdf(draft))
    assert len(pages) == 1
    assert tuple(pages[0].mediabox[2:]) == (612, 792)
    text = pages[0].extract_text()
    assert "Vielen Dank" in text and "12.03.2026" in text and "RECHNUNG" in text
    assert draft["items"][0]["description"] not in text and "IBAN" not in text


def test_hundreds_of_rows_long_word_and_repeated_headers(pdf_client, draft):
    draft["items"] = [
        dict(draft["items"][0], name=f"Line-{index:03d}", description="A service")
        for index in range(210)
    ]
    draft["items"][3]["description"] = "BEGIN\n" + "X" * 4400 + "\nEND"
    draft["totals"] = calculate(draft)
    with pdf_client.application.test_request_context():
        pages = read_pdf(render_pdf(draft))
    texts = [page.extract_text() for page in pages]
    assert len(texts) > 10
    for text in texts:
        assert len(text.strip()) > 10
        if "Line-" in text or "XXXX" in text:
            assert "Description" in text and "Amount" in text
    combined = "".join(texts)
    assert combined.count("X") == 4400
    for row in draft["items"]:
        assert combined.count(row["name"]) == 1


def scan_qr(content):
    """Read the actual symbol in the PDF, including the Swiss cross overlay."""
    with PdfDocument(content) as pdf:
        image = pdf[len(pdf) - 1].render(scale=3).to_pil()
        code = zxingcpp.read_barcode(image, formats=zxingcpp.BarcodeFormat.QRCode)
        assert code and code.valid
        return code.bytes.decode("utf-8").split("\r\n")


def test_swiss_slip_uses_unpaid_balance_and_only_the_creditor_address(pdf_client, draft):
    draft["branding"]["swiss_qr"] = True
    draft["totals"]["balance"] = "902.50"
    slip = payment_slip(draft)
    assert slip["amount"] == "902.50"
    assert slip["creditor"]["house_num"] == "42"
    assert slip["image"].startswith("data:image/png;base64,")
    with pdf_client.application.test_request_context():
        content = render_pdf(draft)
    text = "\n".join(page.extract_text() for page in read_pdf(content))
    assert text.count("Payment part") == 1 and "Receipt" in text
    assert text.count("902.50") == 2
    assert text.count(draft["customer"]["name"]) == text.count(draft["customer"]["address"]) == 1
    assert text.count("Payable by (name/address)") == 2
    lines = scan_qr(content)
    assert lines[4:8] == ["S", draft["business"]["name"], "Limmatstrasse", "42"]
    assert lines[20:27] == [""] * 7
    assert payment_slip(dict(draft, status="paid")) is None
    for invalid in (
        dict(draft, currency="USD"),
        dict(draft, business=dict(draft["business"], postal_code="")),
        dict(draft, currency="EUR", business=dict(draft["business"], iban="CH4431999123000889012")),
        dict(draft, branding=dict(draft["branding"], paper="Letter")),
    ):
        with pytest.raises(ValueError, match="Swiss QR-bill"):
            validate_document(invalid)


def test_open_payer_fields_fit_even_with_wide_text(pdf_client, draft):
    # Exercise both a long creditor and a wide, wrapping RF reference.
    draft["branding"]["swiss_qr"] = True
    draft["business"].update(name="W" * 35, address="W" * 35, postal_code="8001", city="W" * 23)
    draft["number"] = "W" * 21
    with pdf_client.application.test_request_context():
        content = render_pdf(draft)
    with PdfDocument(content) as pdf:
        page = pdf[len(pdf) - 1]
        # PDF coordinates are measured in points from the bottom left.
        marks = []
        for path in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH]):
            rect = tuple(v * 25.4 / 72 for v in path.get_bounds())
            left, bottom, right, top = rect
            if top < 105 and (right - left, top - bottom) == pytest.approx((3, 2), abs=.05):
                marks.append(rect)
        for start, width, height in ((5, 52, 20), (118, 65, 25)):
            corners = [r for r in marks if start - .25 <= r[0] < start + width]
            assert len(corners) >= 4
            low = min(r[1] for r in corners)
            assert low >= (41.5 if start == 5 else 5)
            for x in (start, start + width - 3):
                for y in (low, low + height - 2):
                    assert any((r[0], r[1]) == pytest.approx((x, y), abs=.25) for r in corners)


def check_qr_geometry(content, *, headings=("Receipt", "Payment part")):
    """Check physical output, including placement of the complete 46 mm symbol."""
    pt = 72 / 25.4
    with PdfDocument(content) as pdf:
        page = pdf[len(pdf) - 1]
        assert page.get_size() == pytest.approx((210 * pt, 297 * pt), abs=.1)
        images = [obj.get_bounds() for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE])]
        # PDF coordinates start at the bottom left. The receipt occupies the
        # first 62 mm, followed by a 5 mm quiet zone and the Swiss QR code.
        symbols = [rect for rect in images if rect[3] <= 105 * pt]
        assert len(symbols) == 1
        x0, y0, x1, y1 = symbols[0]
        assert ((x1 - x0) / pt, (y1 - y0) / pt) == pytest.approx((46, 46), abs=.05)
        assert (x0 / pt, y0 / pt) == pytest.approx((67, 42), abs=.25)
        text = page.get_textpage()
        slip = text.get_text_bounded(left=0, top=105 * pt, right=210 * pt, bottom=0)
        for heading in headings:
            assert heading in slip
        assert "Subtotal" not in slip and "PAYMENT DETAILS" not in slip
        text.close()
        page.close()


@pytest.mark.parametrize("template", ["modern", "classic", "swiss"])
def test_saved_invoices_share_the_same_qr_capacity(pdf_client, draft, template):
    # Save and issue through the normal application workflow, then download the
    # persisted snapshot. This includes the logo, both contacts, notes and bank.
    clone = pdf_client.post(f"/api/invoices/{draft['id']}/duplicate", json={}).get_json()
    url = f"/api/invoices/{clone['id']}"
    rows = [dict(draft["items"][i % 3]) for i in range(7)]
    clone["branding"].update(swiss_qr=True, template=template)
    saved = pdf_client.put(url, json={"version": clone["version"], "branding": clone["branding"], "items": rows})
    assert saved.status_code == 200
    issued = pdf_client.post(url + "/issue", json={"version": saved.json["version"]})
    assert issued.status_code == 200
    response = pdf_client.get(f"/invoices/{clone['id']}/pdf")
    pages = read_pdf(response.data)
    assert len(pages) == 1
    text = pages[0].extract_text()
    assert text.count(rows[0]["name"]) == 3
    assert draft["notes"] in text and draft["business"]["bic"] in text
    check_qr_geometry(response.data)


def test_qr_fit_uses_real_wrapping_and_preserves_content(pdf_client, draft):
    draft["branding"].update(swiss_qr=True, template="swiss")
    draft["items"].append(draft["items"][0].copy())
    draft["totals"] = calculate(draft)
    draft["conditions"] = "First term\nSecond term\nThird term\nFourth term"
    with pdf_client.application.test_request_context():
        content = render_pdf(draft)
    pages = read_pdf(content)
    assert len(pages) == 1
    assert "Fourth term" in pages[0].extract_text()
    check_qr_geometry(content)


def test_qr_overflow_moves_summary_and_slip_together(pdf_client, draft):
    draft["branding"].update(swiss_qr=True, template="classic")
    draft["items"] = [dict(draft["items"][0], name=f"Entry-{index:03d}") for index in range(15)]
    draft["totals"] = calculate(draft)
    with pdf_client.application.test_request_context():
        content = render_pdf(draft)
    pages = [page.extract_text() for page in read_pdf(content)]
    assert len(pages) == 2
    assert "Subtotal" in pages[-1] and "Payment part" in pages[-1]
    assert "Payment part" not in pages[0]
    assert all("".join(pages).count(row["name"]) == 1 for row in draft["items"])
    check_qr_geometry(content)


def test_qr_lengthy_text_flows_and_slip_appears_once(pdf_client, draft):
    draft["branding"].update(swiss_qr=True, template="modern")
    draft["notes"] = "X" * 8000
    draft["conditions"] = ("A paragraph of terms and conditions.\n" * 80) + "Last clause"
    with pdf_client.application.test_request_context():
        content = render_pdf(draft)
    pages = [page.extract_text() for page in read_pdf(content)]
    assert len(pages) >= 3 and all(page.strip() for page in pages)
    assert "".join(pages).count("X") == 8000
    assert "".join(pages).count("Payment part") == 1
    assert "Last clause" in pages[-1] and "Payment part" in pages[-1]
    check_qr_geometry(content)
