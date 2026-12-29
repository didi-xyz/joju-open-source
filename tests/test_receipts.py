"""Purchase receipts, using a new in-memory DB and no external recognition calls."""

from app.models import utcnow, utc_timestamp
from joju_mailbox import verified_post
from base64 import b64decode
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from xml.etree import ElementTree
from zipfile import ZipFile

from PIL import Image
from pypdf import PdfWriter
import pytest

from app import create_app, receipt_reader
from app.extensions import db
from app.models import AuditEvent, Membership, Receipt, User
from app.receipts import MAX_FILE


@pytest.fixture
def recognition(monkeypatch):
    # Mock the SDK boundary, leaving the prompt, image encoding, schema and
    # response validation in the test. No key or OCR engine is needed.
    sdk = MagicMock()
    monkeypatch.setattr("openai.OpenAI", sdk)
    ocr = MagicMock(return_value="")
    monkeypatch.setattr(receipt_reader, "_ocr", ocr)
    return SimpleNamespace(sdk=sdk, create=sdk.return_value.__enter__.return_value.responses.create,
                           ocr=ocr)


@pytest.fixture
def app(recognition):
    application = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SECRET_KEY": "receipt-tests-only", "SESSION_COOKIE_SECURE": False,
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False,
        "OPENAI_API_KEY": "", "RECEIPT_MODEL": "test-receipt-vision",
    })
    with application.app_context():
        db.create_all()
    yield application
    with application.app_context():
        db.engine.dispose()


def account(app, name):
    client = app.test_client()
    registered = verified_post(client, "/register?lang=en", data={
        "name": name, "company": f"{name} GmbH", "email": f"{name}@example.test",
        "password": "pass-for-testing",
    })
    assert registered.status_code == 302
    return client


@pytest.fixture
def owner(app):
    return account(app, "anna")


@pytest.fixture
def receipt_pdf(app):
    from weasyprint import HTML

    return HTML(string="<p>Alpine Office Supplies<br>12.04.2024<br>"
                       "Total CHF 1'234.50<br>MWST CHF 92.50</p>").write_pdf()


def blank_pdf(pages=1, *, password=None):
    writer, output = PdfWriter(), BytesIO()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=300)
    if password:
        writer.encrypt(password)
    writer.write(output)
    return output.getvalue()


def image_bytes(color="white"):
    output = BytesIO()
    Image.new("RGB", (80, 110), color).save(output, "PNG")
    return output.getvalue()


def upload(client, data, name="receipt.pdf"):
    return client.post("/api/receipts", data={"file": (BytesIO(data), name)})


def update(client, row, **changes):
    return client.put(f"/api/receipts/{row['id']}", json={"version": row["version"], **changes})


@pytest.mark.parametrize("kind, suffix", [("JPEG", "jpg"), ("WEBP", "webp"), ("HEIF", "heic")])
def test_camera_formats_keep_original_and_generate_preview(owner, recognition, kind, suffix):
    from pillow_heif import register_heif_opener
    register_heif_opener()
    output = BytesIO()
    Image.new("RGB", (320, 440), "white").save(output, kind)
    raw = output.getvalue()
    response = upload(owner, raw, "camera." + suffix)
    assert response.status_code == 201
    row = response.json["receipt"]
    assert row["filename"] == "camera." + suffix
    assert not row["period"]
    assert owner.get(f"/receipts/{row['id']}/original").data == raw
    assert owner.get(f"/receipts/{row['id']}/preview").mimetype == "image/jpeg"


def test_pdf_values_original_preview_and_duplicate(app, owner, recognition, receipt_pdf):
    response = upload(owner, receipt_pdf, "../private/office <copy>.exe")
    assert response.status_code == 201 and response.json["duplicate"] is False
    row = response.json["receipt"]
    assert row["filename"] == "office _copy_.pdf"
    assert row["source"] == "pdf" and row["pdf"] and row["pages"] == 1
    assert row["merchant"] == "Alpine Office Supplies" and row["category"] == "office"
    assert row["day"] == "2024-04-12" and row["period"] == "2024-04"
    assert row["currency"] == "CHF" and Decimal(row["amount"]) == Decimal("1234.50")
    assert Decimal(row["vat"]) == Decimal("92.50")
    recognition.ocr.assert_not_called()
    recognition.sdk.assert_not_called()
    path = f"/receipts/{row['id']}"
    original = owner.get(path + "/original")
    assert original.data == receipt_pdf and original.mimetype == "application/octet-stream"
    assert "attachment" in original.headers["Content-Disposition"]
    assert row["filename"] in original.headers["Content-Disposition"]
    assert original.headers["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in original.headers["Cache-Control"]
    thumbnail = owner.get(path + "/preview")
    assert thumbnail.mimetype == "image/jpeg"
    with Image.open(BytesIO(thumbnail.data)) as image:
        assert image.format == "JPEG" and max(image.size) <= 1350
    assert owner.get(path + "/preview?page=2").status_code == 422
    again = upload(owner, receipt_pdf, "other-name.png")
    assert again.status_code == 200 and again.json == {"duplicate": True, "receipt": row}
    with app.app_context():
        assert Receipt.query.one().digest == sha256(receipt_pdf).hexdigest()
        assert AuditEvent.query.filter_by(action="receipt_uploaded").count() == 1


def test_invalid_receipts_are_never_stored_or_recognized(owner, recognition):
    assert owner.post("/api/receipts").status_code == 422
    for raw in (b"", b"<html>Not a receipt</html>", b"<svg/>", b"%PDF-1.7\nbroken",
                blank_pdf(13), blank_pdf(password="locked"), b"X" * (MAX_FILE + 1)):
        assert upload(owner, raw, "camera.png").status_code == 422
    assert owner.get("/api/receipts").json["total"] == 0
    recognition.ocr.assert_not_called()
    recognition.sdk.assert_not_called()


@pytest.mark.parametrize("evidence", [
    "12.04.2024\n15.04.2024\nTotal CHF 13.00",
    "12.04.2024\nTotal CHF 13.00\nTotal CHF 15.00",
    "12.04.2024\nTotal CHF 13.00\nEUR 12.55",
    "31.02.2024\nTotal CHF 13.00",
    "12.04.2024\nSubtotal CHF 13.00",
    "Échéance : 11.11.2024\nTotal CHF 13.00",
    "Fällig am 12.11.2024\nTotal CHF 13.00",
    "Scadenza\n11.11.2024\nTotal CHF 13.00",
    "Due date: 12.11.2024\nTotal CHF 13.00",
])
def test_uncertain_evidence_does_not_file_a_receipt(evidence):
    values = receipt_reader.parse_text("Hotel Bellavista\n" + evidence)
    assert values["period"] is None
    if evidence.startswith(("Échéance", "Fällig", "Scadenza", "Due date", "31.02", "12.04.2024\n15.")):
        assert values["day"] is None


def test_purchase_date_and_due_date_have_different_meanings():
    row = receipt_reader.parse_text("Atelier\nRechnungsdatum 21.12.2024\nZahlbar bis 21.01.2025\nTotal CHF 99.00")
    assert row["period"] == "2024-12"


@pytest.mark.parametrize("label", [
    "Kaufdatum 6. 04. 2025", "Date d’achat 06/04/25", "Data di acquisto 6 aprile 2025",
    "Purchase date 2025-04-06", "Kaufdatum: 06.04.202514:30",
])
def test_labeled_purchase_day_is_retained_without_price_or_merchant(label):
    values = receipt_reader.parse_text(f"01.04.2025\n{label}\nDruckdatum: 09.04.2025")
    assert values["day"] == date(2025, 4, 6)
    assert values["period"] is None


def test_unfiled_pdf_keeps_date_when_ocr_fails(owner, recognition):
    from weasyprint import HTML
    recognition.ocr.side_effect = RuntimeError("offline")
    raw = HTML(string="<p>Atelier<br>Kaufdatum 18.01.2025</p>").write_pdf()
    result = upload(owner, raw).json["receipt"]
    assert result["day"] == "2025-01-18" and result["period"] == ""


@pytest.mark.parametrize("printed, gross", [
    ("12. März 2024", "1.234,56 EUR"), ("12 mars 2024", "1\u202f234,56 €"),
    ("12 marzo 2024", "EUR 1'234.56"), ("12 March 2024", "1234.56 EUR"),
])
def test_written_dates_and_regional_amounts(printed, gross):
    row = receipt_reader.parse_text(f"Atelier Basel\n{printed}\nTotal {gross}")
    assert row["day"] == date(2024, 3, 12)
    assert row["currency"] == "EUR" and row["amount"] == Decimal("1234.56")


def test_month_filing_with_uncertain_currency(owner, recognition):
    recognition.ocr.return_value = "Alpine Office\n12.04.2024\nTotal 19.90"
    row = upload(owner, image_bytes(), "unknown.png").json["receipt"]
    assert not row["period"] and not row["currency"]
    assert row["day"] == "2024-04-12"
    assert owner.get("/api/receipts/export-count?start=2024-04-01&end=2024-04-30").json["count"] == 0
    edited = update(owner, row, period="2024-02", amount=row["amount"], currency="")
    assert edited.json["period"] == "2024-02" and not edited.json["currency"]
    assert update(owner, edited.json, amount="12.00").status_code == 422


def test_failed_photo_recognition_preserves_original_for_manual_filing(owner, recognition, caplog):
    raw = image_bytes()
    recognition.ocr.side_effect = RuntimeError("private receipt contents")
    result = upload(owner, raw, "2023-08-09.zip")
    assert result.status_code == 201
    row = result.json["receipt"]
    assert row["source"] == "manual" and row["filename"] == "2023-08-09.png"
    assert not row["period"] and not row["day"] and not row["amount"]
    assert owner.get("/api/receipts?folder=unfiled").json["rows"] == [row]
    assert owner.get(f"/receipts/{row['id']}/original").data == raw
    assert "private receipt contents" not in caplog.text


def test_scanned_pages_are_previewable_and_incomplete_reads_need_review(owner, recognition):
    recognition.ocr.side_effect = [
        "Hotel Bellavista\n19.07.2024", "Total CHF 148.80",
        "Hotel Bellavista\n19.07.2024\nTotal CHF 148.80", "", "",
    ]
    short = upload(owner, blank_pdf(2)).json["receipt"]
    assert short["source"] == "ocr" and short["pages"] == 2
    assert short["day"] == "2024-07-19" and short["category"] == "travel"
    assert owner.get(f"/receipts/{short['id']}/preview?page=2").mimetype == "image/jpeg"
    # Only three pages are recognized. The rest must still be retained for review.
    raw = blank_pdf(4)
    long = upload(owner, raw).json["receipt"]
    assert long["pages"] == 4 and long["day"] == long["period"] == ""
    assert recognition.ocr.call_count == 5
    assert owner.get(f"/receipts/{long['id']}/preview?page=4").mimetype == "image/jpeg"
    assert owner.get(f"/receipts/{long['id']}/original").data == raw


def test_correct_month_date_amount_archive_and_restore(owner, receipt_pdf):
    row = upload(owner, receipt_pdf).json["receipt"]
    for changes in ({"period": "2024-13"}, {"day": "2023-02-29"}, {"day": "2023-03-01", "period": "2023-04"},
                    {"amount": "9.50", "vat": "10.00"}, {"amount": "1.234", "currency": "CHF"}):
        assert update(owner, row, **changes).status_code == 422
    corrected = update(owner, row, day="2024-02-29", amount="1’290,90", vat="90,10", category="services").json
    assert corrected["day"] == "2024-02-29" and corrected["period"] == "2024-02"
    assert Decimal(corrected["amount"]) == Decimal("1290.90")
    assert Decimal(corrected["vat"]) == Decimal("90.10") and corrected["source"] == "manual"
    assert update(owner, row, archived=True).status_code == 409
    moved = update(owner, corrected, period="2025-01").json
    assert moved["period"] == "2025-01" and moved["day"] == ""
    assert owner.get("/api/receipts?folder=2024").json["total"] == 0
    assert owner.get("/api/receipts?folder=2025-01").json["rows"] == [moved]
    archived = update(owner, moved, archived=True).json
    assert archived["archived"] and update(owner, archived, note="read only").status_code == 409
    listing = owner.get("/api/receipts?folder=archive").json
    assert listing["counts"] == {"all": 0, "archive": 1, "unfiled": 0}
    assert listing["rows"] == [archived]
    assert owner.get("/receipts/export.zip").status_code == 404
    assert upload(owner, receipt_pdf).json == {"duplicate": True, "receipt": archived}
    restored = update(owner, archived, archived=False).json
    assert not restored["archived"] and restored["period"] == "2025-01"
    assert update(owner, restored, period="").json["period"] == ""
    assert owner.get("/api/receipts?folder=unfiled").json["total"] == 1


def test_anonymous_viewer_and_other_tenant_permissions(app, owner, receipt_pdf):
    row = upload(owner, receipt_pdf).json["receipt"]
    base = f"/receipts/{row['id']}"
    with owner.session_transaction() as session:
        org = session["organization_id"]
    with app.app_context():
        viewer = User(email_verified_at=utcnow(), name="Viewer", email="viewer@example.test")
        viewer.set_password("viewer-test-pass")
        db.session.add(viewer)
        db.session.flush()
        db.session.add(Membership(user_id=viewer.id, organization_id=org, role="viewer"))
        db.session.commit()
    client = app.test_client()
    assert client.get("/api/receipts").status_code == 401
    assert upload(client, receipt_pdf).status_code == 401
    assert client.get(base + "/original").status_code == 302
    assert client.post("/login", data={"email": "viewer@example.test", "password": "viewer-test-pass"}).status_code == 302
    assert client.get("/api/receipts").json["rows"] == [row]
    assert client.get(base + "/original").data == receipt_pdf
    assert client.get(base + "/preview").mimetype == "image/jpeg"
    assert client.get("/receipts/export.xlsx").status_code == 200
    assert upload(client, image_bytes()).status_code == 403
    assert update(client, row, merchant="changed").status_code == 403
    assert update(client, row, archived=True).status_code == 403
    assert client.put("/api/receipts/preferences", json={"ai": True}).status_code == 403
    # An editor may write to the folder but only the owner can opt in.
    with app.app_context():
        Membership.query.filter_by(organization_id=org, role="viewer").one().role = "editor"
        db.session.commit()
    app.config["OPENAI_API_KEY"] = "dummy-unit-test-value"
    assert upload(client, receipt_pdf).json["duplicate"]
    assert client.put("/api/receipts/preferences", json={"ai": True}).status_code == 403
    other = account(app, "luca")
    assert other.get(f"/api/receipts?organization_id={org}").json["rows"] == []
    for url in (base + "/preview", base + "/original", "/receipts/export.zip", "/receipts/export.xlsx"):
        assert other.get(f"{url}?organization_id={org}").status_code == 404
    assert update(other, row, merchant="changed", organization_id=org).status_code == 404
    # File fingerprints have company scope too. The same file can be filed independently.
    second = upload(other, receipt_pdf)
    assert second.status_code == 201 and second.json["receipt"]["id"] != row["id"]
    assert owner.get("/api/receipts").json["rows"] == [row]


def workbook_rows(raw):
    """Inspect Excel's stored cell types and values without a spreadsheet application."""
    with ZipFile(BytesIO(raw)) as book:
        assert book.testzip() is None
        text = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
        strings = ["".join(node.itertext()) for node in text.findall("{*}si")]
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))
        assert not sheet.findall(".//{*}f") and not sheet.findall(".//{*}hyperlink")
        rows = []
        for row in sheet.findall(".//{*}sheetData/{*}row"):
            cells = {}
            for cell in row.findall("{*}c"):
                value = cell.findtext("{*}v")
                key = cell.attrib["r"].rstrip("0123456789")
                cells[key] = strings[int(value)] if cell.get("t") == "s" else Decimal(value) if value else None
            rows.append(cells)
        return rows


def team_reader(app, owner, name, role, permissions=None):
    with owner.session_transaction() as session:
        oid = session["organization_id"]
    with app.app_context():
        user = User(email_verified_at=utcnow(), name=name, email=f"{role}{User.query.count()}@example.test", password_hash="unused")
        db.session.add(user)
        db.session.flush()
        uid = user.id
        stamp = utc_timestamp(user.created_at).isoformat()
        db.session.add(Membership(user_id=uid, organization_id=oid, role=role, permissions=permissions))
        db.session.commit()
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(uid)
        session["login_instance"] = stamp
        session["organization_id"] = oid
    return client, uid


def test_employee_receipt_filter_counts_xlsx_and_zip(app, owner, receipt_pdf):
    staff, staff_id = team_reader(app, owner, "=María", "editor", ["receipts"])
    bookkeeper, _ = team_reader(app, owner, "Bookkeeper", "viewer")
    other = account(app, "other")
    with other.session_transaction() as session:
        other_id = session["_user_id"]
    upload(other, image_bytes("blue"), "other.png")
    anna = upload(owner, image_bytes("orange"), "owner.png").json["receipt"]
    assert anna["uploader"] == "anna"
    update(owner, anna, day="2024-04-12")
    assert owner.get("/api/receipts").json["uploaders"] == []
    staff_row = upload(staff, receipt_pdf, "supplies.pdf").json["receipt"]
    upload(staff, image_bytes("yellow"), "unfiled.png")
    archived = upload(staff, image_bytes("purple"), "archive.png").json["receipt"]
    update(staff, archived, archived=True)
    # Editing a colleague's filing details does not change its author.
    changed = update(owner, staff_row, uploaded_by=other_id, note="reviewed").json
    assert changed["uploader"] == "=María"
    filters = {"uploaded_by":staff_id}
    dates = {**filters, "start":"2024-04-01", "end":"2024-04-30"}
    for reader in (owner, bookkeeper):
        result = reader.get("/api/receipts", query_string=filters).json
        assert {w["name"] for w in result["uploaders"]} == {"anna", "=María"}
        assert {r["uploader"] for r in result["rows"]} == {"=María"}
        assert result["counts"] == {"all":2, "archive":1, "unfiled":1, "2024":1, "2024-04":1}
        assert result["total"] == 2
        assert reader.get("/api/receipts", query_string={**filters, "q":"owner"}).json["total"] == 0
        archive_rows = reader.get("/api/receipts", query_string={**filters, "folder":"archive"}).json["rows"]
        assert [r["id"] for r in archive_rows] == [archived["id"]]
        assert reader.get("/api/receipts/export-count", query_string=dates).json["count"] == 1
        assert reader.get("/api/receipts/export-count", query_string=filters).json["count"] == 2
        header, row = workbook_rows(reader.get("/receipts/export.xlsx", query_string=dates).data)
        assert header["M"] == "Uploaded by" and row["M"] == "=María"
        assert row["A"] == staff_row["id"]
        with ZipFile(BytesIO(reader.get("/receipts/export.zip", query_string=dates).data)) as archive:
            assert archive.namelist() == ["receipts.xlsx", row["J"]]
            assert archive.read(row["J"]) == receipt_pdf
            assert workbook_rows(archive.read("receipts.xlsx")) == [header, row]
        unknown = {"uploaded_by":other_id}
        assert reader.get("/api/receipts", query_string=unknown).json["total"] == 0
        assert reader.get("/receipts/export.xlsx", query_string=unknown).status_code == 404
        assert reader.get("/api/receipts/export-count?uploaded_by=bad").status_code == 422


def test_staff_receipts_have_no_uploader_or_team_directory(app, owner):
    staff, uid = team_reader(app, owner, "Worker", "editor", ["receipts"])
    legacy, _ = team_reader(app, owner, "Legacy", "editor")
    upload(owner, image_bytes("blue"), "manager.png")
    row = upload(staff, image_bytes("green"), "mine.png").json["receipt"]
    assert "uploader" not in row
    listing = staff.get("/api/receipts").json
    assert "uploaders" not in listing and listing["rows"] == [row]
    assert b"rc-worker" not in staff.get("/receipts").data
    for client in (staff, legacy):
        for path in ("/api/receipts", "/api/receipts/export-count", "/receipts/export.xlsx", "/receipts/export.zip"):
            assert client.get(path, query_string={"uploaded_by":uid}).status_code == 403
    header, only_row = workbook_rows(staff.get("/receipts/export.xlsx").data)
    assert "M" not in header and only_row["A"] == row["id"]
    assert "uploaders" not in legacy.get("/api/receipts").json
    assert legacy.get("/api/receipts").json["rows"][0]["uploader"] == "Worker"
    with app.app_context():
        Membership.query.filter_by(user_id=uid).delete()
        db.session.commit()
    assert owner.get("/api/receipts", query_string={"uploaded_by":uid}).json["rows"][0]["uploader"] == "Worker"


def remove(client, row):
    return client.delete(f"/api/receipts/{row['id']}", json={"version": row["version"]})


def test_permanent_removal_checks_versions_and_never_reuses_deleted_urls(app, owner, receipt_pdf):
    row = upload(owner, receipt_pdf, "sensitive-receipt.pdf").json["receipt"]
    url = f"/api/receipts/{row['id']}"
    assert owner.delete(url, json={}).status_code == 422
    edited = update(owner, row, note="Confidential travel note").json
    assert remove(owner, row).status_code == 409
    assert owner.delete(url, json={"version":edited["version"]},
                        headers={"X-Joju-Workspace":"not-my-company"}).status_code == 409
    archived = update(owner, edited, archived=True).json
    assert remove(owner, edited).status_code == 409
    assert owner.get(f"/receipts/{row['id']}/original").data == receipt_pdf
    # Exercise a database that predates the minimal audit payload.
    with app.app_context():
        event = AuditEvent.query.filter_by(action="receipt_uploaded").one()
        assert event.details == {"receipt":row["id"]}
        event.details = {"receipt":row["id"], "digest":sha256(receipt_pdf).hexdigest(), "source":"pdf"}
        legacy = AuditEvent.query.filter_by(action="receipt_updated").one()
        legacy.details = {"receipt":row["id"], "period":"2024-04"}
        db.session.commit()
    assert remove(owner, archived).status_code == 204
    assert remove(owner, archived).status_code == 404
    assert owner.get("/api/receipts?folder=archive").json["counts"] == {"all":0, "archive":0, "unfiled":0}
    assert owner.get("/api/receipts/export-count").json == {"count":0}
    for suffix in ("zip", "xlsx"):
        assert owner.get(f"/receipts/export.{suffix}").status_code == 404
    with app.app_context():
        assert not Receipt.query.count()
        events = AuditEvent.query.filter(AuditEvent.action.startswith("receipt_")).order_by(AuditEvent.id).all()
        assert [e.action for e in events] == ["receipt_uploaded","receipt_updated","receipt_archived","receipt_deleted"]
        assert all(e.actor_id and e.details == {"receipt":row["id"]} for e in events)
    replacement = upload(owner, receipt_pdf, "second.pdf")
    assert replacement.status_code == 201 and not replacement.json["duplicate"]
    assert replacement.json["receipt"]["id"] != row["id"]
    for action in ("original","preview"):
        assert owner.get(f"/receipts/{row['id']}/{action}").status_code == 404
    assert owner.post(url+"/find-date").status_code == 404
    assert remove(owner, row).status_code == 404
    assert owner.get("/api/receipts").json["total"] == 1


def test_only_admin_or_author_with_receipt_access_can_delete(app, owner):
    staff, staff_id = team_reader(app, owner, "Worker", "editor", ["receipts"])
    viewer, _ = team_reader(app, owner, "Viewer", "viewer")
    legacy, _ = team_reader(app, owner, "Legacy", "editor")
    outsider = account(app, "outsider")
    first = upload(owner, image_bytes("green"), "admin.png").json["receipt"]
    worker = upload(staff, image_bytes("red"), "worker.png").json["receipt"]
    other = upload(outsider, image_bytes("green"), "outside.png").json["receipt"]
    assert b'rc-delete-btn' not in viewer.get("/receipts").data
    assert remove(viewer, first).status_code == 403
    assert remove(owner, other).status_code == 404
    assert remove(outsider, worker).status_code == 404
    assert remove(app.test_client(), first).status_code == 401
    assert all(not r["can_delete"] for r in legacy.get("/api/receipts").json["rows"])
    for client in (legacy, staff):
        assert remove(client, first).status_code == 404
        own = upload(client, image_bytes("white")).json["receipt"]
        assert remove(client, own).status_code == 204
    with app.app_context():
        Membership.query.filter_by(user_id=staff_id).one().permissions = ["projects"]
        db.session.commit()
    assert remove(staff, worker).status_code == 403
    assert remove(owner, worker).status_code == 204
    assert owner.get("/api/receipts").json["rows"] == [first]
    assert outsider.get("/api/receipts").json["rows"] == [other]
    with app.app_context():
        assert AuditEvent.query.filter_by(action="receipt_deleted").count() == 3


def test_deletion_excludes_active_receipt_from_list_counts_and_exports(app, owner):
    staff, uid = team_reader(app, owner, "Worker", "editor", ["receipts"])
    keep = image_bytes("orange")
    keep_row = update(owner, upload(owner, keep).json["receipt"], day="2025-02-12").json
    doomed = update(staff, upload(staff, image_bytes("yellow")).json["receipt"], day="2025-02-13").json
    assert remove(owner, doomed).status_code == 204
    listing = owner.get("/api/receipts").json
    assert listing["uploaders"] == [] and listing["counts"]["2025-02"] == 1
    assert owner.get(f"/api/receipts/export-count?uploaded_by={uid}").json == {"count":0}
    assert owner.get("/api/receipts/export-count?start=2025-02-13&end=2025-02-13").json == {"count":0}
    header, kept = workbook_rows(owner.get("/receipts/export.xlsx?folder=2025").data)
    assert kept["A"] == keep_row["id"] and kept["M"] == "anna"
    with ZipFile(BytesIO(owner.get("/receipts/export.zip?folder=2025-02").data)) as archive:
        assert archive.namelist() == ["receipts.xlsx", kept["J"]]
        assert archive.read(kept["J"]) == keep
        assert workbook_rows(archive.read("receipts.xlsx")) == [header, kept]


def test_excel_dates_numbers_and_zip_index_match_filtered_originals(owner, receipt_pdf):
    first = upload(owner, receipt_pdf).json["receipt"]
    note = "=1+1"
    first = update(owner, first, note=note).json
    raw = image_bytes()
    second = upload(owner, raw, "../../camera.jpg").json["receipt"]
    second = update(owner, second, merchant="../../Café", period="2024-05").json
    upload(owner, image_bytes("green"), "unfiled.png")
    query = "?start=2024-04-12&end=2024-05-01"
    assert owner.get("/api/receipts/export-count" + query).json == {"count": 2}
    response = owner.get("/receipts/export.xlsx" + query)
    assert response.status_code == 200 and "attachment" in response.headers["Content-Disposition"]
    header, april, may = workbook_rows(response.data)
    assert header["A"] == "ID" and header["L"] == "SHA-256"
    assert april["C"] == (date(2024, 4, 12) - date(1899, 12, 30)).days
    assert april["A"] == first["id"] and april["I"] == note
    assert april["G"] == Decimal("1234.50") and april["H"] == Decimal("92.50")
    assert april["L"] == sha256(receipt_pdf).hexdigest()
    assert may["A"] == second["id"] and may["B"] == "2024-05" and may["C"] is None
    assert may["K"] == "camera.png" and may["L"] == sha256(raw).hexdigest()
    streamed = owner.get("/receipts/export.zip" + query, buffered=True)
    assert streamed.mimetype == "application/zip"
    with ZipFile(BytesIO(streamed.data)) as bundle:
        assert bundle.testzip() is None
        assert set(bundle.namelist()) == {"receipts.xlsx", april["J"], may["J"]}
        assert april["J"].startswith("2024/04/") and may["J"].startswith("2024/05/")
        assert ".." not in may["J"] and bundle.read(may["J"]) == raw
        assert bundle.read(april["J"]) == receipt_pdf
        assert workbook_rows(bundle.read("receipts.xlsx")) == [header, april, may]
    assert owner.get("/receipts/export.xlsx?start=2024-04-13&end=2024-04-30").status_code == 404
    assert owner.get("/receipts/export.xlsx?start=2024-05-01&end=2024-04-01").status_code == 422
    assert len(workbook_rows(owner.get("/receipts/export.xlsx?folder=2024-04").data)) == 2


def test_vision_needs_owner_opt_in_and_sends_only_normalized_images(app, owner, recognition):
    endpoint = "/api/receipts/preferences"
    assert owner.put(endpoint, json={"ai": True}).status_code == 400
    app.config["OPENAI_API_KEY"] = "dummy-unit-test-value"
    assert upload(owner, image_bytes("green")).status_code == 201
    recognition.sdk.assert_not_called()
    assert owner.put(endpoint, json={"ai": True}).json == {"ai": True}
    data = dict(merchant="Restaurant Eden", date="2024-04-02", date_as_printed="02.04.2024",
                currency="CHF", gross="108.10", vat="8.10", category="meals", certain=True)
    recognition.create.return_value = SimpleNamespace(status="completed", output_text=json.dumps(data))
    raw = image_bytes("yellow")
    response = upload(owner, raw, "confidential-customer-name.png")
    row = response.json["receipt"]
    assert not response.json["fallback"] and row["source"] == "openai"
    assert row["day"] == "2024-04-02" and row["period"] == "2024-04" and row["category"] == "meals"
    request = recognition.create.call_args.kwargs
    assert request["model"] == "test-receipt-vision" and request["store"] is False
    assert request["text"]["format"]["strict"] is True
    assert "confidential-customer-name" not in str(request)
    prompt, photo = request["input"][0]["content"]
    assert prompt["type"] == "input_text" and photo["type"] == "input_image"
    prefix, encoded = photo["image_url"].split(",", 1)
    assert prefix == "data:image/jpeg;base64"
    with Image.open(BytesIO(b64decode(encoded, validate=True))) as image:
        assert image.format == "JPEG"
    assert upload(owner, raw).json["duplicate"]
    assert upload(account(app, "marc"), image_bytes("red")).status_code == 201
    recognition.create.assert_called_once()
    # A mismatch between the transcription and the proposed date needs review.
    recognition.create.return_value.output_text = json.dumps(dict(data, date="2024-02-04"))
    ambiguous = upload(owner, image_bytes("blue")).json["receipt"]
    assert ambiguous["day"] == ambiguous["period"] == ""
    assert owner.put(endpoint, json={"ai": False}).json == {"ai": False}
    assert upload(owner, image_bytes("purple")).status_code == 201
    assert recognition.create.call_count == 2


def test_vision_failure_uses_local_pdf_without_logging_payload(app, owner, recognition, receipt_pdf, caplog):
    app.config["OPENAI_API_KEY"] = "dummy-unit-test-value"
    assert owner.put("/api/receipts/preferences", json={"ai": True}).status_code == 200
    recognition.create.side_effect = TimeoutError("private financial information")
    result = upload(owner, receipt_pdf)
    assert result.status_code == 201 and result.json["fallback"] is True
    row = result.json["receipt"]
    assert row["source"] == "pdf" and row["period"] == "2024-04"
    assert "private financial information" not in caplog.text
    recognition.create.assert_called_once()
