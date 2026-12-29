"""Invoice, quote and receipt output, using the same markup for web and print."""

from base64 import b64encode
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache, partial
from io import BytesIO
from pathlib import Path
import re

from babel import Locale
from babel.dates import format_date
from babel.numbers import format_decimal
from flask import Blueprint, abort, current_app, g, jsonify, request, send_file
from flask_login import login_required
from werkzeug.utils import secure_filename

from . import services
from .extensions import limiter
from .finance import PRECISIONS
from .i18n import LOCALES, format_date as calendar_date, translate as localize
from .swiss import document_reference, includes_payment_slip, payment_slip
from .validation import BRANDING

bp = Blueprint("documents", __name__)
STATIC = Path(__file__).parent / "static"


def _image(data):
    return "data:image/png;base64," + b64encode(data).decode("ascii") if data else ""


def _template(name, **context):
    # No Flask context processors here. Flask-Login would load the signed-in
    # account even when rendering an entirely anonymous, transient invoice.
    return current_app.jinja_env.get_template(name).render(**context)


def _description_parts(text):
    """Bound each table row so even page-length words or newlines can paginate."""
    while text:
        # Prefer to keep words intact. Never discard non-space characters.
        end = min(len(text), 380)
        newlines = list(re.finditer(r"\n", text[:end]))
        if len(newlines) >= 12:
            end = newlines[11].end()
        elif end < len(text):
            boundary = text.rfind(" ", 280, end)
            if boundary >= 0:
                end = boundary + 1
        yield text[:end]
        text = text[end:]


def _line_rows(data):
    show = data["branding"]["show_description"]
    for index, item in enumerate(data["items"]):
        parts = list(_description_parts(item.get("description") if show else "")) or [""]
        line = data["totals"]["lines"][index]
        saving = None
        if Decimal(item.get("discount") or 0):
            # Compare the two displayed amounts, so a half-cent never creates
            # a discrepancy between the printed saving and the actual line.
            raw = Decimal(item["price"]) * Decimal(item.get("quantity", "1"))
            net = Decimal(line)
            saving = raw.quantize(net, rounding=ROUND_HALF_UP) - net
        for pos, part in enumerate(parts):
            yield item, line, part, pos == 0, pos == len(parts) - 1, saving


def _palette(accent):
    # A bright accent is useful in rules and tints, but cannot be used for white-page text.
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        raise ValueError("Invalid accent color.")
    rgb = bytes.fromhex(accent[1:])
    tint = "#" + bytes((c + 255 * 12) // 13 for c in rgb).hex()
    level = sum(c * w for c, w in zip(rgb, [299, 587, 114])) // 1000
    ink = "#" + bytes(c * 116 // max(116, level) for c in rgb).hex()
    return ink, tint


def _qr_layout(data):
    """Choose an initial density for both the interactive preview and the PDF."""
    if len(data["totals"]["taxes"]) > 8:
        return {}
    # Short text fits beside the totals. Longer blocks need the full printable
    # width and normal page breaking, particularly for multi-paragraph terms.
    notes = data.get("notes") or ""
    bank = data["business"]
    instructions = data.get("payment_instructions") or ""
    payment_text = "".join(bank.get(key) or "" for key in ("bank", "iban", "bic")) + instructions
    side_notes = bool(notes) and len(notes) <= 110 and notes.count("\n") <= 1
    side_payment = (data["branding"]["show_payment"] and bool(payment_text)
                    and len(payment_text) <= 130 and instructions.count("\n") <= 1)
    # Count approximate printed lines, including descriptions. The PDF renderer
    # checks actual pagination too, since addresses and logos vary in height.
    lines = len(data["items"]) + sum(bool(Decimal(item.get("discount") or 0)) for item in data["items"])
    if data["branding"]["show_description"]:
        lines += sum((len(item.get("description") or "") + 39) // 40 for item in data["items"])
    return {"side_notes": side_notes, "side_payment": side_payment, "tight": lines > 8}


def _document(data, *, payment=None, preview=False, inline_logo=None):
    language = data.get("language", "en")
    locale = Locale.parse(LOCALES[language])
    digits = PRECISIONS[data["currency"]]
    style = {**BRANDING, **data["branding"]}
    ink, tint = _palette(style["accent"])
    customer = data.get("customer") or {}
    sender = data["business"]
    logo = sender.get("logo")

    def translate(en, de, fr=None, it=None):
        return localize(language, en, de, fr, it)

    if payment:
        methods = {"Bank transfer": "Überweisung", "Cash": "Barzahlung", "Card": "Karte", "Other": "Sonstige"}
        if payment.get("method") in methods:
            method = payment["method"]
            payment = {**payment, "method": translate(method, methods[method])}

    def fmt(value, *, money=False, price=False):
        decimals = digits if money or price else 0
        optional = 0 if money else 4 - decimals
        pattern = "#,##0" + (("." + "0" * decimals + "#" * optional) if decimals + optional else "")
        return format_decimal(Decimal(value or 0), pattern, locale=locale)

    def fmt_date(value):
        if not value:
            return "—"
        # Keep the appearance of English invoices issued before date preferences.
        if "date_format" not in data and language == "en" and data.get("state") in ("issued", "cancelled"):
            day = date.fromisoformat(value) if isinstance(value, str) else value
            return format_date(day, "MMM d, yyyy", locale=locale)
        return calendar_date(value, data.get("date_format"))

    warning = ""
    slip = None
    demo = g.get("public_demo", False)
    # A new trial draft has QR enabled before the visitor enters a price.
    empty_demo = demo and preview and data.get("status") == "draft" and not Decimal(data["totals"]["balance"])
    if not payment and not empty_demo:
        try:
            slip = payment_slip(data, demo=demo)
        except ValueError as exc:
            if not preview:
                raise
            warning = str(exc)

    markup = _template(
        "documents/invoice.html",
        doc=data, branding=style, business=sender, customer=customer, payment=payment,
        payment_reference=None if payment else document_reference(data),
        logo=_image(inline_logo if inline_logo is not None else services.logo_bytes(logo) if logo else None),
        placeholders=preview and inline_logo is not None,
        totals=data["totals"], rows=_line_rows(data), amount=fmt,
        money=lambda value: fmt(value, money=True), day=fmt_date, t=translate,
        countries=locale.territories, accent=ink, tint=tint, swiss=slip, warning=warning,
        **(_qr_layout(data) if slip else {}),
    )
    return markup, warning


def validate_document(data):
    """Validate optional payment information before a document is issued."""
    payment_slip(data, validate_only=True)


def preview_html(data):
    return _document(data, preview=True)[0]


@lru_cache(maxsize=1)
def print_fonts():
    # Embed only packaged fonts. The HTML renderer never needs file or network access.
    fonts = []
    for weight in (400, 500, 600, 700):
        raw = (STATIC / "fonts" / f"inter-{weight}.woff2").read_bytes()
        fonts.append(
            f'@font-face {{font-family:Inter;font-weight:{weight};'
            f'src:url(data:font/woff2;base64,{b64encode(raw).decode("ascii")}) format("woff2");}}'
        )
    return "".join(fonts)


@lru_cache(maxsize=1)
def _print_styles():
    return print_fonts() + (STATIC / "document.css").read_text(encoding="utf-8")


def render_pdf(data, *, payment=None, inline_logo=None):
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    markup, _ = _document(data, payment=payment, inline_logo=inline_logo)
    has_qr = not payment and includes_payment_slip(data)
    fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False, fail_on_errors=True)

    def layout(tight=False):
        page = _template(
            "documents/print.html", doc=data, markup=markup, styles=_print_styles(),
            paper="Letter" if data["branding"]["paper"] == "Letter" else "A4",
            has_qr=has_qr, tight=tight,
        )
        return HTML(string=page, url_fetcher=fetcher).render()

    result = layout()
    if has_qr and len(result.pages) == 2 and not _qr_layout(data).get("tight"):
        # Tighten only the invoice's spacing. The QR section must always retain
        # its physical size. Do not force genuinely long content onto one page.
        compact = layout(tight=True)
        if len(compact.pages) == 1:
            result = compact
    return result.write_pdf()


def render_invoice_pdf(invoice):
    """Render a persisted invoice or quote and append only its own selected files.

    The guest editor, preview payloads and payment receipts cannot provide file IDs.
    Only appended sheets are normalized to A4. The invoice and QR slip stay untouched.
    """
    from pypdf import PdfWriter
    from .attachment_pages import append_attachment

    data = services.serialize_invoice(invoice, original=True)
    original = render_pdf(data)
    selected = [a for a in services.invoice_attachments(invoice) if a.append_to_pdf]
    if not selected:
        return original
    try:
        merged = PdfWriter(clone_from=BytesIO(original))
        for attachment in selected:
            append_attachment(merged, attachment)
        stream = BytesIO()
        merged.write(stream)
        return stream.getvalue()
    except Exception as exc:
        raise ValueError("An attachment could not be added to the PDF. Check the files or send them separately.") from exc


def _download(content, name):
    result = send_file(
        BytesIO(content), mimetype="application/pdf",
        as_attachment=request.args.get("inline") != "1",
        download_name=(secure_filename(name) or "document") + ".pdf",
        max_age=0, conditional=False,
    )
    result.cache_control.private = True
    result.cache_control.no_store = True
    return result


@bp.post("/api/preview")
@login_required
@limiter.limit("600 per minute")
def preview():
    data = services.preview(request.get_json())
    markup, warning = _document(data, preview=True)
    return jsonify(html=markup, totals=data["totals"], warning=warning)


@bp.get("/invoices/<int:id>/pdf")
@login_required
@limiter.limit("30 per minute")
def invoice_pdf(id):
    invoice = services.get_invoice(id)
    if "version" in request.args:
        from .api import version_check
        version_check(invoice, request.args)
    return _download(render_invoice_pdf(invoice), invoice.number)


@bp.get("/customers/<int:customer_id>/statement.pdf")
@login_required
@limiter.limit("20 per minute")
def customer_statement(customer_id):
    """A fresh, read-only snapshot. The browser never supplies balances or rows."""
    from sqlalchemy.orm import load_only
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    from .access import owned, scoped
    from .i18n import LANGUAGES, business_today, format_decimal as money
    from .models import Customer, Invoice
    from .validation import choice

    customer = owned(Customer, customer_id)
    profile = services.get_profile()
    currency = choice(request.args.get("currency", customer.currency), PRECISIONS, "currency")
    scope = choice(request.args.get("scope", "all"), ("all", "overdue"), "scope")
    lang = choice(request.args.get("lang", profile["language"]), LANGUAGES, "language")
    tr = partial(localize, lang)
    today = business_today()
    invoices = scoped(Invoice).filter_by(kind="invoice", state="issued", customer_id=customer.id,
                                         currency=currency).filter(Invoice.filing != "trash").options(load_only(
        Invoice.number, Invoice.issue_date, Invoice.due_date, Invoice.total, Invoice.reminder_fees,
        Invoice.paid, Invoice.fees_paid, Invoice.credited,
    ))
    if scope == "overdue":
        invoices = invoices.filter(Invoice.due_date < today)
    rows = [row for row in invoices.order_by(Invoice.due_date, Invoice.id) if row.balance > 0]
    if not rows:
        abort(409, tr("No open invoices in this selection.", "Keine offenen Rechnungen für diese Auswahl.",
                      "Aucune facture ouverte pour cette sélection.", "Nessuna fattura aperta per questa selezione."))
    totals = {
        "open": sum(row.balance for row in rows),
        "overdue": sum(row.balance for row in rows if row.due_date < today),
        "fees": sum(row.reminder_fees or 0 for row in rows),
        "paid": sum(row.received for row in rows),
        "billed": sum(row.total_due for row in rows),
    }
    title = (tr("Overdue invoices", "Überfällige Rechnungen", "Factures échues", "Fatture scadute")
             if scope == "overdue" else
             tr("Open invoices", "Offene Rechnungen", "Factures ouvertes", "Fatture aperte"))
    markup = _template(
        "documents/statement.html", fonts=print_fonts(), profile=profile, customer=customer,
        title=title, lang=lang, tr=tr, rows=rows, today=today, currency=currency, totals=totals,
        amount=partial(money, currency=currency, language=lang),
        day=partial(calendar_date, pattern=profile["date_format"]), demo=g.get("public_demo", False),
    )
    fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False, fail_on_errors=True)
    pdf = HTML(string=markup, url_fetcher=fetcher).write_pdf()
    return _download(pdf, f"{title}-{currency}-{today.isoformat()}")


@bp.get("/payments/<int:id>/receipt")
@login_required
@limiter.limit("30 per minute")
def receipt(id):
    payment = services.get_payment(id)
    if payment["reversed"] or payment["reverses_id"] is not None:
        abort(409, "This payment was reversed. No receipt is available.")
    data = services.serialize_invoice(services.get_invoice(payment["invoice_id"]))
    return _download(render_pdf(data, payment=payment), f"Receipt-{data['number']}-{id}")
