"""Exercise attachment selection through real, isolated document and delivery paths."""

from joju_mailbox import verified_post
from contextlib import closing
from io import BytesIO
from urllib.parse import urlsplit
from zipfile import ZipFile

from PIL import Image, ImageChops, ImageStat
from playwright.sync_api import expect
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, RectangleObject
import pypdfium2 as pdfium
import pytest

from app import create_app
from app.extensions import db
from app.models import Attachment


@pytest.fixture
def app():
    application = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "attachment-tests", "SESSION_COOKIE_SECURE": False,
        "RATELIMIT_ENABLED": False, "SMTP_HOST": None, "PUBLIC_URL": "",
    })
    with application.app_context():
        db.create_all()
    yield application
    with application.app_context():
        db.engine.dispose()


def register(app, name="anna"):
    c = app.test_client()
    result = verified_post(c, "/register?lang=en", data={
        "name": name, "company": "Alpine Studio", "email": f"{name}@example.test", "password": "example-pass",
    })
    assert result.status_code == 302
    return c


def draft(c, kind="invoice"):
    doc = c.post("/api/invoices", json={"client_id": "document-" + kind, "kind": kind}).json
    path = f'/api/invoices/{doc["id"]}'
    assert c.put(path, json={"version": doc["version"], "customer": {"name": "Riviera SA"},
                             "items": [{"name": "Design", "price": "440"}]}).status_code == 200
    return path


def upload(c, path, data, name="support.pdf", **options):
    return c.post(path + "/attachments", data={"file": (BytesIO(data), name), **options})


def pages(content):
    return PdfReader(BytesIO(content)).pages


def pdf(count=1, encrypted=False):
    writer, output = PdfWriter(), BytesIO()
    for i in range(count):
        page = writer.add_blank_page(width=300 + i, height=440)
        if i % 2:
            page.rotate(90)
    writer.add_metadata({"/Title": "Uploader metadata"})
    if encrypted:
        writer.encrypt("locked")
    writer.write(output)
    return output.getvalue()


def photo(fmt="PNG"):
    output = BytesIO()
    Image.new("RGB", (140, 80), "green").save(output, fmt)
    return output.getvalue()


def assert_a4(page):
    assert tuple(page.mediabox) == pytest.approx((0, 0, 210 * 72 / 25.4, 297 * 72 / 25.4))
    assert page.cropbox == page.mediabox and page.rotation == 0


def marked_pdf():
    """Visible green landscape area, blue top-left corner and red cropped edges."""
    writer, output = PdfWriter(), BytesIO()
    for rotation in (0, 90, 180, 270):
        page = writer.add_blank_page(width=600, height=500)
        page.mediabox = RectangleObject([-100, -120, 500, 380])
        page.cropbox = RectangleObject([10, -80, 310, 100])
        page.rotate(rotation)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        colors, words = DecodedStreamObject(), DecodedStreamObject()
        colors.set_data(b"1 0 0 rg -100 -120 600 500 re f\n0 1 0 rg 10 -80 300 180 re f\n"
                        b"0 0 1 rg 10 55 45 45 re f\n")
        words.set_data(f"0 g BT /F1 12 Tf 60 20 Td (Sheet {rotation}) Tj ET".encode())
        page.replace_contents(ArrayObject([colors, words]))
    writer.write(output)
    return output.getvalue()


def assert_centered(image, ratio):
    red, green, _ = image.split()
    area = ImageChops.subtract(green, red).point(lambda v: 255 if v > 90 else 0)
    left, top, right, bottom = area.getbbox()
    assert left + right == pytest.approx(image.width, abs=3)
    assert top + bottom == pytest.approx(image.height, abs=3)
    assert (right - left) / (bottom - top) == pytest.approx(ratio, abs=0.01)
    return left, top, right, bottom


def test_cropped_translated_and_rotated_vector_pages_match_preview(app):
    c = register(app)
    path = draft(c)
    doc = upload(c, path, marked_pdf()).json
    [file] = doc["attachments"]
    url = f"{path}/attachments/{file['id']}/preview"
    merged = c.get(path.removeprefix("/api") + "/pdf").data
    result = pages(merged)
    assert len(result) == 5
    with pdfium.PdfDocument(merged) as printed:
        for index, angle in enumerate((0, 90, 180, 270), start=1):
            page = result[index]
            assert_a4(page)
            assert f"Sheet {angle}" in page.extract_text() and len(page.images) == 0
            response = c.get(f"{url}/{index}")
            assert response.status_code == 200 and response.mimetype == "image/jpeg"
            assert response.cache_control.private and response.cache_control.no_store
            image = Image.open(BytesIO(response.data)).convert("RGB")
            assert image.height == 1350 and image.width == pytest.approx(1350 * 210 / 297, abs=1)
            left, top, right, bottom = assert_centered(image, 180 / 300 if angle % 180 else 300 / 180)
            # The opening marker must follow the declared display rotation.
            x = left + 25 if angle in (0, 270) else right - 25
            y = top + 25 if angle in (0, 90) else bottom - 25
            assert image.getpixel((x, y))[2] > 240
            assert min(image.getpixel((4, 4))) > 245  # outside original crop, not red
            with closing(printed[index]) as saved, closing(saved.render(scale=1350 / saved.get_height())) as bitmap:
                diff = ImageChops.difference(image, bitmap.to_pil().convert("RGB"))
                assert max(ImageStat.Stat(diff).mean) < 2


def test_photos_are_upright_portrait_a4_even_for_letter_quotes(app):
    c = register(app)
    path = draft(c, "quote")
    doc = c.get(path).json
    assert c.put(path, json={"version": doc["version"],
                             "branding": {**doc["branding"], "paper": "Letter"}}).status_code == 200
    photo_with_rotation = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    image = Image.new("RGB", (140, 80), "green")
    image.paste("blue", (0, 0, 20, 20))
    image.save(photo_with_rotation, "JPEG", exif=exif)
    upload(c, path, photo_with_rotation.getvalue(), "phone.jpg")
    doc = upload(c, path, photo(), "wide.png").json
    saved_pdf = c.get(path.removeprefix("/api") + "/pdf").data
    merged = pages(saved_pdf)
    assert len(merged) == 3 and merged[0].mediabox.width == 612  # Letter invoice body unchanged
    for index, file in enumerate(doc["attachments"], start=1):
        assert_a4(merged[index])
        response = c.get(f"{path}/attachments/{file['id']}/preview/1")
        preview = Image.open(BytesIO(response.data))
        aspect = 80 / 140 if index == 1 else 140 / 80
        box = assert_centered(preview, aspect)
        _, top, right, _ = box
        with pdfium.PdfDocument(saved_pdf) as printed, closing(printed[index]) as page:
            with closing(page.render(scale=1350 / page.get_height())) as bitmap:
                assert assert_centered(bitmap.to_pil().convert("RGB"), aspect) == pytest.approx(box, abs=3)
        if index == 1:
            assert preview.getpixel((right - 50, top + 50))[2] > 220


def test_preview_requires_account_and_matching_document_file_page_and_append_choice(app):
    c = register(app)
    path = draft(c)
    [file] = upload(c, path, pdf(2)).json["attachments"]
    url = f"/attachments/{file['id']}/preview/"
    assert c.get(path + url + "2").status_code == 200
    assert c.get(path + url + "0").status_code == 404
    assert c.get(path + url + "3").status_code == 404
    assert c.get(draft(c, "quote") + url + "1").status_code == 404
    assert app.test_client().get(path + url + "1").status_code == 401
    assert register(app, "outside").get(path + url + "1").status_code == 404
    doc = upload(c, path, photo(), "separate.png", append_to_pdf="false").json
    assert c.get(f"{path}/attachments/{doc['attachments'][1]['id']}/preview/1").status_code == 404
    with app.app_context():
        db.session.get(Attachment, file["id"]).page_count = None
        db.session.commit()
    edit = path + "/attachments/" + str(file["id"])
    updated = c.patch(edit, json={"version": doc["version"], "append_to_pdf": False}).json
    assert c.get(path + url + "1").status_code == 404
    enabled = c.patch(edit, json={"version": updated["version"], "append_to_pdf": True}).json
    assert enabled["attachments"][0]["page_count"] == 2


def test_phone_images_merge_as_normal_pages(app):
    from pillow_heif import register_heif_opener
    register_heif_opener()
    client = register(app)
    path = draft(client)
    for fmt in ("HEIF", "WEBP"):
        response = upload(client, path, photo(fmt), "timesheet." + fmt.lower())
        assert response.status_code == 200
    result = client.get(path.removeprefix("/api") + "/pdf")
    assert len(pages(result.data)) == 3


def test_download_print_share_zip_and_payment_receipt(app):
    c = register(app)
    path = draft(c)
    first = upload(c, path, pdf(3)).json
    assert first["attachments"][0]["page_count"] == 3
    second = upload(c, path, photo("JPEG"), "landscape.jpg").json
    assert all(a["append_to_pdf"] for a in second["attachments"])
    third = upload(c, path, pdf(2), append_to_pdf="false").json
    assert not third["attachments"][-1]["append_to_pdf"]
    issued = c.post(path + "/issue", json={"version": third["version"]}).json
    assert issued["state"] == "issued"
    assert c.patch(path + "/attachments/1", json={"version": issued["version"], "append_to_pdf": False}).status_code == 409
    download = f'/invoices/{issued["id"]}/pdf'
    other = register(app, "basil")
    assert other.get(download).status_code == 404
    assert other.get(first["attachments"][0]["url"]).status_code == 404
    link = urlsplit(c.post(path + "/share").json["url"]).path
    public = app.test_client()
    assert public.get(first["attachments"][0]["url"]).status_code == 401
    archive = c.get("/statistics/export.zip", buffered=True)
    with ZipFile(BytesIO(archive.data)) as bundle:
        [part] = bundle.namelist()
        exported = bundle.read(part)
    for raw in (c.get(download).data, c.get(download + "?inline=1").data, public.get(link).data, exported):
        doc = pages(raw)
        assert len(doc) == 5 and "Riviera SA" in doc[0].extract_text()
        for page in doc:
            assert_a4(page)
        assert len(doc[4].images) == 1
        assert b"Uploader metadata" not in raw
    payment = c.post(path + "/payments", json={"amount": "10"}).json["payments"][0]
    assert len(pages(c.get(f'/payments/{payment["id"]}/receipt').data)) == 1
    assert c.post(path + "/duplicate").json["attachments"] == []


def test_quote_toggles_require_revision_and_ownership_and_preserve_existing_rows(app):
    c = register(app)
    path = draft(c, "quote")
    doc = upload(c, path, photo(), "scan.png").json
    attachment = doc["attachments"][0]
    edit = path + "/attachments/" + str(attachment["id"])
    download = f'/invoices/{doc["id"]}/pdf'
    change = {"version": doc["version"], "append_to_pdf": False}
    assert register(app, "outsider").patch(edit, json=change).status_code == 404
    assert c.patch(edit, json=dict(change, append_to_pdf="false")).status_code == 422
    assert c.patch(edit, json=change).status_code == 200
    assert c.patch(edit, json=change).status_code == 409
    assert len(pages(c.get(download).data)) == 1
    with app.app_context():
        original = db.session.get(Attachment, attachment["id"])
        old = Attachment(organization_id=original.organization_id, invoice_id=original.invoice_id,
                         name="legacy.pdf", mime_type="application/pdf", content=pdf(2))
        db.session.add(old)
        db.session.commit()
    doc = c.get(path).json
    assert doc["attachments"][1]["append_to_pdf"] is False
    assert c.patch(edit, json={"version": doc["version"], "append_to_pdf": True}).status_code == 200
    doc = upload(c, path, pdf()).json
    assert doc["attachments"][1]["page_count"] == 2
    assert c.post(path + "/issue", json={"version": doc["version"]}).status_code == 200
    assert len(pages(c.get(download).data)) == 3


def test_bearer_pdf_includes_selected_pages_without_private_attachment_links(app):
    owner = register(app)
    key = owner.post("/api/settings/keys", json={"name": "ERP", "can_issue": False}).json["secret"]
    headers = {"Authorization": "Bearer " + key, "Idempotency-Key": "request-123"}
    integration = app.test_client()
    doc = integration.post("/api/v1/invoices", headers=headers, json={
        "customer": {"name": "Riviera SA"}, "items": [{"name": "Design", "price": "20.00"}],
    }).json
    path = f'/api/invoices/{doc["id"]}'
    upload(owner, path, pdf(2))
    upload(owner, path, photo(), "scan.png", append_to_pdf="false")
    assert "attachments" not in integration.get(path.replace("/api/", "/api/v1/"), headers=headers).json
    assert len(pages(integration.get(doc["pdf_url"], headers=headers).data)) == 3


def test_page_file_and_combined_size_limits(app, monkeypatch):
    c = register(app)
    path = draft(c)
    for raw in (pdf(251), pdf(encrypted=True), b"%PDF-broken", b"<svg>", b"x" * (15 * 1024 * 1024 + 1)):
        assert upload(c, path, raw).status_code == 422
    assert upload(c, path, pdf(250)).status_code == 200
    assert upload(c, path, pdf(250)).status_code == 200
    assert "500" in upload(c, path, photo()).json["error"]
    doc = c.get(path).json
    assert len(doc["attachments"]) == 2
    assert len(pages(c.get(f'/invoices/{doc["id"]}/pdf').data)) == 501
    monkeypatch.setattr("app.uploads.TOTAL_BYTES", 100)
    assert "40 MB" in upload(c, path, pdf()).json["error"]


def test_signed_and_interactive_content_is_not_silently_stripped(app):
    c = register(app)
    path = draft(c)
    writer, stream = PdfWriter(), BytesIO()
    page = writer.add_blank_page(width=200, height=300)
    signature = DictionaryObject({NameObject("/FT"): NameObject("/Sig")})
    writer.root_object[NameObject("/AcroForm")] = DictionaryObject({
        NameObject("/Fields"): ArrayObject([signature]),
    })
    writer.write(stream)
    response = upload(c, path, stream.getvalue())
    assert response.status_code == 422 and "signatures" in response.json["error"]
    del writer.root_object["/AcroForm"]
    page[NameObject("/Annots")] = ArrayObject([DictionaryObject({NameObject("/Subtype"): NameObject("/Ink")})])
    stream = BytesIO()
    writer.write(stream)
    response = upload(c, path, stream.getvalue())
    assert response.status_code == 422 and "markings" in response.json["error"]
    assert c.get(path).json["attachments"] == []


def test_broken_merges_block_issuing_and_large_mail_stops_before_smtp(app, monkeypatch):
    c = register(app)
    path = draft(c)
    doc = upload(c, path, pdf()).json
    with app.app_context():
        Attachment.query.one().content = b"%PDF-invalid"
        db.session.commit()
    failure = c.post(path + "/issue", json={"version": doc["version"]})
    assert failure.status_code == 422 and "attachment" in failure.json["error"]
    assert c.get(path).json["state"] == "draft"
    with app.app_context():
        Attachment.query.one().content = pdf()
        db.session.commit()
    assert c.post(path + "/issue", json={"version": doc["version"]}).status_code == 200
    app.config.update(SMTP_HOST="unused.test", SMTP_FROM="sender@example.test")
    monkeypatch.setattr("app.lifecycle.MAX_EMAIL_FILES", 1)
    monkeypatch.setattr("smtplib.SMTP", lambda *a, **kw: pytest.fail("SMTP must not open"))
    failure = c.post(path + "/email-draft", json={"email": "recipient@example.test"})
    assert failure.status_code == 422 and "17 MB" in failure.json["error"]
    assert c.get(path).json["delivery_status"] == "unsent"


def test_mobile_upload_multiple_and_change_inclusion(page, live_url):
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.locator("summary").filter(has_text="Attachments").click()
    page.get_by_label("Upload attachment").set_input_files([
        {"name": "work.pdf", "mimeType": "application/pdf", "buffer": pdf(3)},
        {"name": "site.png", "mimeType": "image/png", "buffer": photo()},
    ])
    checks = page.get_by_role("checkbox", name="Append to PDF")
    expect(checks).to_have_count(2, timeout=30000)
    expect(checks.first).to_be_checked()
    with page.expect_response(lambda r: r.request.method == "PATCH") as changed:
        checks.first.uncheck()
    assert changed.value.status == 200
    expect(checks.first).not_to_be_checked()
    expect(page.get_by_role("link", name="Preview full PDF")).to_be_visible(timeout=15000)
    assert page.locator(".edit-body").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.reload()
    page.locator("summary").filter(has_text="Attachments").click()
    expect(checks.first).not_to_be_checked()
    expect(checks.last).to_be_checked()
    assert len(pages(page.request.get(live_url + "/invoices/8/pdf").body())) == 2
