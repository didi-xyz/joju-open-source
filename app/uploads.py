"""Size-limited uploads stored outside the web root with tenant-controlled reads."""

from io import BytesIO
from pathlib import Path

from flask import Response, abort, jsonify, request, send_file
from PIL import Image, ImageOps
from sqlalchemy import func
from werkzeug.utils import secure_filename

from .access import audit, org_id, owned, scoped
from .api import bp, commit_invoice, must_be, payload, version_check
from .attachment_pages import page_layout, preview_jpeg
from .extensions import db, limiter
from .models import Attachment, utcnow
from .services import get_invoice, invoice_attachments

MAX_FILES = 10
MAX_PAGES = 250
TOTAL_PAGES = 500
TOTAL_BYTES = 40 * 1024 * 1024


def _image(raw, *, attachment=False):
    megapixels, side = (32, 3000) if attachment else (12, 2200)
    formats = ["JPEG", "PNG"]
    if attachment:
        from pillow_heif import register_heif_opener
        register_heif_opener()
        formats.extend(["HEIF", "WEBP"])
    try:
        with Image.open(BytesIO(raw), formats=formats) as source:
            if source.width * source.height > megapixels * 1_000_000 or getattr(source, "n_frames", 1) != 1:
                raise ValueError(f"Choose a still image of up to {megapixels} megapixels.")
            jpeg = attachment and source.format in ("JPEG", "HEIF", "WEBP") and "A" not in source.getbands()
            source.thumbnail((side, side), Image.Resampling.LANCZOS)
            image = ImageOps.exif_transpose(source).convert("RGB" if jpeg else "RGBA")
            image.info.clear()  # Do not disclose GPS, camera or comment metadata.
            stream = BytesIO()
            if jpeg:
                image.save(stream, "JPEG", quality=94)
            else:
                image.save(stream, "PNG")
            return stream.getvalue()
    except (Image.DecompressionBombError, OSError, SyntaxError) as exc:
        if attachment:
            raise ValueError("Choose a readable photo or an unlocked PDF.") from exc
        raise ValueError("Select a valid PNG or JPEG image.") from exc


class _PrintCopyRequired(ValueError):
    """Removing interactive content would change the visible or signed document."""


def _pdf(raw):
    from pypdf import PdfReader, PdfWriter

    # Rebuild from page contents. Do not preserve PDF forms, actions or annotations.
    try:
        pdf = PdfReader(BytesIO(raw), strict=True)
        if pdf.is_encrypted or not 1 <= len(pdf.pages) <= MAX_PAGES:
            raise ValueError
        form = pdf.root_object.get("/AcroForm")
        form = form.get_object() if form else {}
        if ("/Fields" in form and form["/Fields"]) or form.get("/XFA") or pdf.root_object.get("/Perms"):
            raise _PrintCopyRequired(
                "Use a print-ready PDF without forms or digital signatures. Send signed originals directly."
            )
        result = PdfWriter()
        for page in pdf.pages:
            page_layout(page)  # Validate visible bounds and rotation before storage.
            if any(a.get_object().get("/Subtype") in {"/Widget", "/Ink", "/Stamp", "/FreeText", "/Redact"}
                   for a in page.annotations or []):
                raise _PrintCopyRequired(
                    "This PDF contains form fields or markings. Export a print-ready copy with them visible."
                )
            result.add_page(page, excluded_keys=["/AA", "/Annots", "/PresSteps", "/Metadata", "/AF"])
        stream = BytesIO()
        result.write(stream)
    except _PrintCopyRequired:
        raise
    except Exception as exc:
        raise ValueError(f"Choose a readable, unencrypted PDF of up to {MAX_PAGES} pages.") from exc
    return stream.getvalue(), len(pdf.pages)


def _page_count(row):
    from pypdf import PdfReader

    if row.page_count is not None:
        return row.page_count
    return len(PdfReader(BytesIO(row.content)).pages) if row.mime_type == "application/pdf" else 1


def _check_capacity(invoice, pages, size):
    files = invoice_attachments(invoice)
    total = scoped(Attachment).filter_by(invoice_id=invoice.id).with_entities(
        func.sum(func.length(Attachment.content))
    ).scalar() or 0
    if total + size > TOTAL_BYTES:
        raise ValueError("Keep all attachments together under 40 MB.")
    for row in files:
        # Old uploads predate page counts. Read these only when modifying a draft.
        if row.page_count is None:
            row.page_count = _page_count(row)
        pages += row.page_count
    if pages > TOTAL_PAGES:
        raise ValueError(f"Attach up to {TOTAL_PAGES} pages in total.")


def _upload(invoice=None):
    file = request.files.get("file")
    if not file or not file.filename:
        raise ValueError("Select a file.")
    maximum = (15 if invoice else 2) * 1024 * 1024
    raw = file.read(maximum + 1)
    if not raw or len(raw) > maximum:
        raise ValueError(f"Choose a nonempty file of at most {maximum // 1024 // 1024} MB.")
    stem = secure_filename(Path(file.filename).stem)[:120] or "file"
    append = request.form.get("append_to_pdf", "true") if invoice else "false"
    if append not in {"true", "false"}:
        raise ValueError("Choose whether to append this file to the PDF.")
    if invoice and raw.startswith(b"%PDF-"):
        content, pages = _pdf(raw)
        ext, mime = ".pdf", "application/pdf"
    else:
        content = _image(raw, attachment=invoice is not None)
        ext, mime = (".jpg", "image/jpeg") if content.startswith(b"\xff\xd8") else (".png", "image/png")
        pages = 1 if invoice else None
    if len(content) > maximum:
        raise ValueError("Processed file is too large. Reduce its dimensions or page count.")
    if invoice:
        _check_capacity(invoice, pages, len(content))
    attachment = Attachment(organization_id=org_id(), content=content, mime_type=mime,
                            append_to_pdf=append == "true", page_count=pages,
                            invoice_id=invoice.id if invoice else None, name=stem + ext)
    db.session.add(attachment)
    return attachment


@bp.post("/logo")
@limiter.limit("20 per minute")
def logo_upload():
    logo = _upload()
    audit("logo_uploaded")
    db.session.commit()
    return jsonify(url=f"/api/logos/{logo.id}"), 201


@bp.get("/logos/<int:logo_id>")
def logo_download(logo_id):
    logo = scoped(Attachment).filter_by(id=logo_id, invoice_id=None).first_or_404()
    return send_file(BytesIO(logo.content), mimetype="image/png", download_name=logo.name)


@bp.post("/invoices/<int:invoice_id>/attachments")
@bp.delete("/invoices/<int:invoice_id>/attachments/<int:attachment_id>")
@bp.patch("/invoices/<int:invoice_id>/attachments/<int:attachment_id>")
@limiter.limit("30 per minute")
def attachments(invoice_id, attachment_id=None):
    invoice = get_invoice(invoice_id)
    must_be(invoice, "draft")
    if "version" in request.args:
        version_check(invoice, request.args)
    if attachment_id is not None:
        row = scoped(Attachment).filter_by(id=attachment_id, invoice_id=invoice.id).first_or_404()
        if request.method == "PATCH":
            body = payload()
            version_check(invoice, body)
            if type(body.get("append_to_pdf")) is not bool:
                raise ValueError("Choose whether to append this file to the PDF.")
            row.append_to_pdf = body["append_to_pdf"]
            if row.append_to_pdf:
                row.page_count = _page_count(row)
            action = "attachment_appended" if row.append_to_pdf else "attachment_separate"
        else:
            db.session.delete(row)
            action = "attachment_removed"
    else:
        if len(invoice_attachments(invoice)) >= MAX_FILES:
            raise ValueError(f"Attach up to {MAX_FILES} files.")
        row = _upload(invoice)
        action = "attachment_added"
    invoice.updated_at = utcnow()
    audit(action, invoice=invoice, details={"detail": row.name})
    return commit_invoice(invoice)


@bp.get("/attachments/<int:attachment_id>")
def download(attachment_id):
    row = owned(Attachment, attachment_id)
    if row.invoice_id is None:
        abort(404)
    return send_file(BytesIO(row.content), mimetype=row.mime_type, as_attachment=True,
                     download_name=row.name)


@bp.get("/invoices/<int:invoice_id>/attachments/<int:attachment_id>/preview/<int:page>")
@limiter.limit("180 per minute")
def attachment_preview(invoice_id, attachment_id, page):
    invoice = get_invoice(invoice_id)
    row = scoped(Attachment).filter_by(id=attachment_id, invoice_id=invoice.id, append_to_pdf=True).first_or_404()
    if not 1 <= page <= MAX_PAGES or page > _page_count(row):
        abort(404)
    try:
        data = preview_jpeg(row, page)
    except Exception as exc:
        raise ValueError("Could not preview this attachment. Check the file and try again.") from exc
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "private, no-store"})
