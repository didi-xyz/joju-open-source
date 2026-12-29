"""Portrait A4 attachment sheets shared by PDF exports and single-page previews."""

from base64 import b64encode
from contextlib import closing
from io import BytesIO
from math import ceil, isfinite

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, RectangleObject


# PDF points, rounded to the same precision as WeasyPrint's A4 MediaBox.
WIDTH, HEIGHT = (round(mm * 72 / 25.4, 6) for mm in (210, 297))
PREVIEW_HEIGHT = 1350
PHOTO_MARGIN_MM = 8


def _photo_page(attachment):
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    encoded = b64encode(attachment.content).decode("ascii")
    markup = (
        f"<style>@page {{size:A4 portrait;margin:{PHOTO_MARGIN_MM}mm}}"
        "html,body {height:100%;margin:0} img {display:block;width:100%;height:100%;object-fit:contain}"
        f'</style><img src="data:{attachment.mime_type};base64,{encoded}">'
    )
    fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False, fail_on_errors=True)
    return HTML(string=markup, url_fetcher=fetcher).write_pdf()


def page_layout(page):
    """Map the visible rectangle to A4, applying the viewer's clockwise rotation."""
    media, crop = page.mediabox, page.cropbox
    left, bottom = max(media.left, crop.left), max(media.bottom, crop.bottom)
    right, top = min(media.right, crop.right), min(media.top, crop.top)
    w, h = right - left, top - bottom
    rotation = page.rotation % 360
    if not all(isfinite(v) for v in (left, bottom, right, top)) or w <= 0 or h <= 0 or rotation % 90:
        raise ValueError("Invalid PDF page bounds or rotation.")
    # Move the rotated lower-left corner to (0, 0). CropBox and MediaBox
    # coordinates can differ and both can start outside the positive quadrant.
    a, b, c, d, x, y = {
        0: (1, 0, 0, 1, -left, -bottom),
        90: (0, -1, 1, 0, -bottom, right),
        180: (-1, 0, 0, -1, right, top),
        270: (0, 1, -1, 0, top, -left),
    }[rotation]
    width, height = (h, w) if rotation in (90, 270) else (w, h)
    scale = min(WIDTH / width, HEIGHT / height)
    tx = x * scale + (WIDTH - width * scale) / 2
    ty = y * scale + (HEIGHT - height * scale) / 2
    return (a * scale, b * scale, c * scale, d * scale, tx, ty), (left, bottom, w, h)


def _append_page(writer, source):
    matrix, visible = page_layout(source)
    page = writer.add_page(source, excluded_keys=["/Annots", "/AA", "/PresSteps", "/AF", "/Metadata"])
    for key in ("/Rotate", "/UserUnit", "/CropBox", "/ArtBox", "/BleedBox", "/TrimBox"):
        page.pop(key, None)
    page.mediabox = RectangleObject([0, 0, WIDTH, HEIGHT])
    if "/Contents" not in page:
        return

    # Wrap the existing content streams without decoding or rasterizing them.
    # Clip before painting to keep cropped-out content out of the new margins.
    def numbers(values):
        return " ".join(f"{v:.10f}".rstrip("0").rstrip(".") for v in values)

    start, end = DecodedStreamObject(), DecodedStreamObject()
    start.set_data(f"q\n{numbers(matrix)} cm\n{numbers(visible)} re W n\n".encode("ascii"))
    end.set_data(b"\nQ\n")
    # Remove the page's reference before replace_contents so other pages that
    # share these streams keep their own, unchanged references.
    original = page.pop("/Contents").get_object()
    streams = original if isinstance(original, ArrayObject) else [original]
    page.replace_contents(ArrayObject([start, *(s.get_object() for s in streams), end]))


def append_attachment(writer, attachment, *, page_number=None):
    if attachment.mime_type == "application/pdf":
        content = attachment.content
    elif attachment.mime_type in {"image/jpeg", "image/png"}:
        content = _photo_page(attachment)
    else:
        raise ValueError("Unsupported attachment type.")
    source = PdfReader(BytesIO(content), strict=True)
    if not source.pages or (attachment.page_count and len(source.pages) != attachment.page_count):
        raise ValueError("Invalid attachment page count.")
    pages = source.pages if page_number is None else [source.pages[page_number - 1]]
    for page in pages:
        _append_page(writer, page)


def preview_jpeg(attachment, page_number):
    import pypdfium2 as pdfium
    from .receipt_reader import _pdf_lock, jpeg

    if attachment.mime_type in {"image/jpeg", "image/png"}:
        # The upload already applied EXIF orientation. Fit it directly into
        # the same printable area, avoiding HTML layout and a PDF round trip.
        width = ceil(PREVIEW_HEIGHT * WIDTH / HEIGHT)
        margin = round(PREVIEW_HEIGHT * PHOTO_MARGIN_MM / 297)
        sheet = Image.new("RGB", (width, PREVIEW_HEIGHT), "white")
        with Image.open(BytesIO(attachment.content), formats=("PNG", "JPEG")) as source:
            factor = min((width - 2 * margin) / source.width, (PREVIEW_HEIGHT - 2 * margin) / source.height)
            size = tuple(max(1, round(px * factor)) for px in source.size)
            photo = source.resize(size, Image.Resampling.LANCZOS)
            origin = ((width - photo.width) // 2, (PREVIEW_HEIGHT - photo.height) // 2)
            sheet.paste(photo, origin, photo if "A" in photo.getbands() else None)
        return jpeg(sheet)

    # Build and rasterize only the requested sheet, even for a 250-page upload.
    writer, stream = PdfWriter(), BytesIO()
    append_attachment(writer, attachment, page_number=page_number)
    writer.write(stream)
    with _pdf_lock, pdfium.PdfDocument(stream.getvalue()) as doc, closing(doc[0]) as page:
        with closing(page.render(scale=PREVIEW_HEIGHT / page.get_height())) as bitmap:
            image = bitmap.to_pil().convert("RGB")
    return jpeg(image)
