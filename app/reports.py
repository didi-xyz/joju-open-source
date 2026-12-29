"""Issue-date reports. Keep each currency separate and stream multi-file exports."""

import csv
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO, StringIO
from zipfile import ZIP_STORED, ZipFile

from babel.dates import format_date as babel_date
from flask import Blueprint, Response, abort, render_template, request, send_file, stream_with_context
from flask_login import login_required
from sqlalchemy import func
from werkzeug.utils import secure_filename

from .access import can_access, scoped
from .business_report import business_data, business_pdf, business_workbook
from .extensions import db, limiter
from .finance import PRECISIONS
from .i18n import business_today, format_date, format_decimal, translate
from .models import CreditNote, Customer, Invoice
from .rendering import render_invoice_pdf
from .services import get_profile, status_fields
from .validation import choice, integer, iso_date
from .workbooks import workbook

bp = Blueprint("reports", __name__)
PAGE_SIZE = 12


@bp.get("/customers/export.xlsx")
@login_required
@limiter.limit("10 per minute")
def export_customers():
    language = get_profile()["language"]
    archived = choice(request.args.get("filing", "active"), ("active", "archived"), "folder") == "archived"

    def tr(*labels):
        return translate(language, *labels)

    title = tr("Customers", "Kunden", "Clients", "Clienti")
    if archived:
        title += " - " + tr("Archive", "Archiv", "Archives", "Archivio")
    headings = [
        tr("Customer", "Kunde", "Client", "Cliente"),
        tr("Contact person", "Kontaktperson", "Personne de contact", "Persona di contatto"),
        tr("Email", "E-Mail", "E-mail", "Email"),
        tr("Phone", "Telefon", "Téléphone", "Telefono"),
        tr("Billing address", "Rechnungsadresse", "Adresse de facturation", "Indirizzo di fatturazione"),
        tr("Postal code", "PLZ", "Code postal", "CAP"),
        tr("City", "Ort", "Ville", "Località"),
        tr("Country", "Land", "Pays", "Paese"),
        tr("Tax ID", "Steuernummer", "Numéro fiscal", "Codice fiscale"),
        tr("Payment terms (days)", "Zahlungsfrist (Tage)", "Délai de paiement (jours)", "Termine di pagamento (giorni)"),
        tr("Currency", "Währung", "Devise", "Valuta"),
    ]
    rows = scoped(Customer).filter_by(archived=archived).with_entities(
        Customer.name, Customer.contact, Customer.email, Customer.phone,
        Customer.address, Customer.postal_code, Customer.city, Customer.country,
        Customer.tax_id, Customer.terms, Customer.currency,
    ).order_by(Customer.name, Customer.id).yield_per(500)
    return send_file(
        BytesIO(workbook(title, headings, rows)),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True, download_name=f"{title.lower()}-{business_today()}.xlsx", conditional=False,
    )


def presets(today):
    month = today.replace(day=1)
    previous = month - timedelta(days=1)
    quarter = month.replace(month=((today.month - 1) // 3) * 3 + 1)
    last_quarter = quarter - timedelta(days=1)
    year = today.replace(month=1, day=1)
    return {
        "month": (month, today),
        "previous": (previous.replace(day=1), previous),
        "90days": (today - timedelta(days=89), today),
        "quarter": (quarter, today),
        "lastquarter": (last_quarter.replace(month=last_quarter.month - 2, day=1), last_quarter),
        "year": (year, today),
        "lastyear": (year.replace(year=year.year - 1), year - timedelta(days=1)),
    }


def selection():
    args = request.args
    if "start" in args or "end" in args:
        start = iso_date(args.get("start"), "start")
        end = iso_date(args.get("end"), "end")
    else:
        start, end = presets(business_today())["90days"]
    if start > end:
        raise ValueError("The end date must be on or after the start date.")
    currency = args.get("currency", "all")
    if currency != "all" and currency not in PRECISIONS:
        raise ValueError("Unsupported currency.")
    return start, end, currency


def invoices(start, end):
    return scoped(Invoice).filter(
        Invoice.kind == "invoice", Invoice.issue_date.between(start, end),
        Invoice.state.in_(("issued", "cancelled")),
    )


def payment_status_filter(query, today):
    """Filter the invoice register and its exports identically, including reminder fees."""
    focus = request.args.get("status", "")
    if not focus:
        return focus, query
    billed = Invoice.total - Invoice.credited + Invoice.reminder_fees
    paid = Invoice.paid + Invoice.fees_paid
    if focus == "outstanding":
        condition = billed > paid
    elif focus == "received":
        condition = paid > 0
    elif focus == "overdue":
        condition = (billed > paid) & (Invoice.due_date < today)
    elif focus == "paid":
        condition = billed <= paid
    elif focus == "partial":
        condition = (billed > paid) & (paid > 0)
    elif focus == "open":
        condition = (billed > paid) & (paid == 0)
    else:
        abort(422, translate(get_profile()["language"], "Invalid payment status.", "Ungültiger Zahlungsstatus.",
                             "État de paiement invalide.", "Stato di pagamento non valido."))
    return focus, query.filter(Invoice.state == "issued", condition)


@dataclass
class Totals:
    count: int = 0
    total: Decimal = Decimal(0)
    paid: Decimal = Decimal(0)
    credited: Decimal = Decimal(0)
    refunded: Decimal = Decimal(0)
    refundable: Decimal = Decimal(0)

    @property
    def balance(self):
        return self.total - self.paid + self.refundable

    def add(self, total, paid, credited=0, refunded=0):
        self.count += 1
        self.total += total
        self.paid += paid
        self.credited += credited
        self.refunded += refunded
        # Excess cash on one invoice must never offset another customer's debt.
        self.refundable += max(0, paid - total)


def intervals(start, end):
    """Daily, weekly, monthly, quarterly or multi-year buckets. Clip both ends."""
    days = (end - start).days + 1
    if days <= 91:
        length = 1 if days <= 14 else 7
        for n in range(0, days, length):
            yield (start + timedelta(days=n), start + timedelta(days=min(n + length, days) - 1))
        return
    months = (end.year - start.year) * 12 + end.month - start.month + 1
    stride = 1 if months <= 13 else 3 if months <= 36 else (months + 11) // 12
    current = start
    while True:
        year, index = divmod(current.year * 12 + current.month - 1 + stride, 12)
        if (year, index + 1) > (end.year, end.month):
            yield current, end
            break
        boundary = date(year, index + 1, 1)
        yield current, boundary - timedelta(days=1)
        current = boundary


def percentage(value, total):
    if not total:
        return 0
    return (value * 100 / total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def overview(query, start, end, currency, language, today):
    periods = list(intervals(start, end))
    buckets = [Totals() for _ in periods]
    total = Totals()
    breakdown = {key: Totals() for key in ("paid", "partial", "open", "overdue")}
    active = query.filter_by(state="issued", currency=currency)
    values = active.with_entities(Invoice.issue_date, Invoice.due_date, Invoice.total - Invoice.credited + Invoice.reminder_fees,
                                  Invoice.paid + Invoice.fees_paid, Invoice.credited, Invoice.refunded)
    index = 0
    for issued, due, billed, paid, credited, refunded in values.order_by(Invoice.issue_date).yield_per(500):
        while issued > periods[index][1]:
            index += 1
        total.add(billed, paid, credited, refunded)
        buckets[index].add(billed, paid, credited, refunded)
        key = "paid" if paid >= billed else "partial" if paid > 0 else "open"
        breakdown[key].add(billed, paid)
        if paid < billed and due < today:
            breakdown["overdue"].add(billed, paid)
    ceiling = max((row.total for row in buckets), default=Decimal(0))
    days = (end - start).days + 1
    label = "d MMM" if days <= 91 else "MMM" if days <= 366 else "MMM yy" if days <= 4380 else "yyyy"
    bars = [
        {
            "label": babel_date(first, label, locale=language), "start": first, "end": last,
            "values": row, "height": percentage(row.total, ceiling),
            "collected": percentage(row.paid - row.refundable, row.total),
        }
        for (first, last), row in zip(periods, buckets)
    ]
    return {
        "total": total, "breakdown": breakdown, "bars": bars,
        "collected": percentage(total.paid - total.refundable, total.total), "maximum": ceiling,
    }


def _page(count):
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    return min(integer(request.args.get("page", "1"), "page", 1), pages), pages


def _business_visible():
    return can_access("statistics") and can_access("expenses")


@bp.get("/statistics/business.<extension>")
@login_required
@limiter.limit("6 per minute")
def export_business(extension):
    return business_download(extension)


def business_download(extension):
    if extension not in {"xlsx", "pdf"}:
        abort(404)
    if not _business_visible():
        abort(403)
    start, end, currency = selection()
    profile = get_profile()
    if currency == "all":
        currency = profile["currency"]
    report = business_data(start, end, currency, profile)
    if extension == "pdf":
        data, mime = business_pdf(report), "application/pdf"
    else:
        data = business_workbook(report)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return send_file(BytesIO(data), mimetype=mime, as_attachment=True, conditional=False,
                     download_name=f"joju_{start}_{end}_{currency}.{extension}")


@bp.get("/statistics")
@login_required
def statistics():
    start, end, selected = selection()
    profile = get_profile()
    language = profile["language"]
    today = business_today()
    choices = presets(today)
    preset = next((key for key, dates in choices.items() if dates == (start, end)), "custom")
    home = profile["currency"]
    business_visible = _business_visible()
    if request.args.get("view") == "business":
        if not business_visible:
            abort(403)
        selected = home if selected == "all" else selected
        report = business_data(start, end, selected, profile)
        entries = report["entries"]
        page, pages = _page(len(entries))
        stop = len(entries) - (page - 1) * PAGE_SIZE
        return render_template(
            "reports.html", start=start, end=end, currency=selected, codes=sorted(PRECISIONS),
            preset=preset, choices=choices, business_visible=True, business=report, counts={}, cancelled={},
            day=report["day"], money=report["money"], page=page, pages=pages,
            rows=entries[max(0, stop - PAGE_SIZE):stop][::-1],
        )
    query = invoices(start, end)
    focus, register = payment_status_filter(query, today)
    counts = defaultdict(int)
    cancelled = defaultdict(int)
    grouped = register.with_entities(
        Invoice.currency, Invoice.state, func.count(Invoice.id),
    ).group_by(Invoice.currency, Invoice.state)
    for code, state, count in grouped:
        if state == "issued":
            counts[code] = count
        else:
            cancelled[code] = count
    if selected == "all":
        selected = home if home in counts else min(counts, default=home)
    currencies = scoped(Invoice).filter_by(kind="invoice").with_entities(Invoice.currency).distinct()
    codes = sorted({code for code, in currencies} | {selected, home})
    page, pages = _page(counts[selected])
    rows = register.filter_by(state="issued", currency=selected).order_by(
        Invoice.issue_date.desc(), Invoice.id.desc()).offset((page - 1) * PAGE_SIZE)
    return render_template(
        "reports.html", start=start, end=end, currency=selected, codes=codes,
        preset=preset, choices=choices, counts=counts, cancelled=cancelled, business_visible=business_visible,
        money=lambda value: format_decimal(value, selected, language),
        day=lambda value: format_date(value, profile["date_format"]),
        focus=focus, status_fields=status_fields, today=today, page=page, pages=pages, rows=rows.limit(PAGE_SIZE).all(),
        **overview(query, start, end, selected, language, today),
    )


class _ZipBuffer:
    """Unseekable output for zipfile. Flush each invoice immediately to the browser."""

    def __init__(self):
        self.chunks = []

    def write(self, chunk):
        self.chunks.append(chunk)
        return len(chunk)

    def flush(self):
        pass

    def drain(self):
        yield from filter(None, self.chunks)
        self.chunks.clear()


def _stream_rows(rows, batch_size):
    # Flask has torn down the view's session before the response iterator runs.
    # Use the stream's session so its teardown releases the database cursor.
    return rows.with_session(db.session()).yield_per(batch_size)


def zip_stream(rows):
    from .credit_notes import credit_pdf
    from .reminders import letters, pdf_bytes

    output = _ZipBuffer()
    with ZipFile(output, mode="w", compression=ZIP_STORED, allowZip64=True) as archive:
        for row in _stream_rows(rows, 1):
            name = secure_filename(row.number) or "invoice"
            path = f"{row.issue_date.isoformat()}_{name}_{row.id}.pdf"
            archive.writestr(path, render_invoice_pdf(row))
            yield from output.drain()
            if row.credited:
                for note in CreditNote.query.filter_by(invoice_id=row.id, organization_id=row.organization_id):
                    archive.writestr(f"credit-notes/{secure_filename(note.number)}_{note.id}.pdf", credit_pdf(row, note))
                    yield from output.drain()
            if row.reminder_count:
                for reminder in letters(row):
                    archive.writestr(f"reminders/{name}_{row.id}_{reminder.level}.pdf", pdf_bytes(row, reminder))
                    yield from output.drain()
    yield from output.drain()


def safe_cell(value):
    # Prevent spreadsheet software from evaluating user-controlled text as a formula.
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def csv_stream(rows, language, today):
    output = StringIO(newline="")
    writer = csv.writer(output)

    def line(*columns):
        output.seek(0)
        output.truncate()
        writer.writerow(columns)
        return output.getvalue().encode("utf-8")

    def t(*words):
        return translate(language, *words)

    yield b"\xef\xbb\xbf" + line(
        t("Invoice", "Rechnung", "Facture", "Fattura"),
        t("Customer", "Kunde", "Client", "Cliente"),
        t("Issue date", "Rechnungsdatum", "Date d’émission", "Data di emissione"),
        t("Due date", "Fällig am", "Échéance", "Scadenza"),
        t("Currency", "Währung", "Devise", "Valuta"),
        t("Total", "Gesamt", "Total", "Totale"),
        t("Paid", "Bezahlt", "Payé", "Pagato"),
        t("Balance", "Offen", "Solde", "Saldo"),
        t("Status", "Status", "Statut", "Stato"),
        t("Invoice amount", "Rechnungsbetrag", "Montant facturé", "Importo fattura"),
        t("Reminder fees", "Mahngebühren", "Frais de rappel", "Spese di sollecito"),
        t("Payment status", "Zahlungsstatus", "État du paiement", "Stato del pagamento"),
        t("Overdue", "Überfällig", "En retard", "Scaduta"),
        t("Credit notes", "Gutschriften", "Avoirs", "Note di credito"),
        t("Refunded", "Zurückerstattet", "Remboursé", "Rimborsato"),
        t("Refund due", "Rückzahlung offen", "À rembourser", "Da rimborsare"),
    )
    for row in _stream_rows(rows, 50):
        spec = f".{PRECISIONS[row.currency]}f"
        fields = status_fields(row, today)
        yield line(
            safe_cell(row.number), safe_cell((row.customer or {}).get("name", "")),
            row.issue_date, row.due_date, row.currency, format(row.total_due, spec), format(row.received, spec),
            format(row.balance if row.state == "issued" else 0, spec), fields["status"],
            format(row.total, spec), format(row.reminder_fees, spec),
            fields["payment_state"], int(fields["is_overdue"]),
            format(row.credited, spec), format(row.refunded, spec), format(row.refundable, spec),
        )


@bp.get("/statistics/export.<extension>")
@login_required
@limiter.limit("6 per minute")
def export(extension):
    if extension not in ("csv", "zip"):
        abort(404)
    start, end, currency = selection()
    today = business_today()
    focus, rows = payment_status_filter(invoices(start, end), today)
    if request.args.get("cancelled") != "1":
        rows = rows.filter_by(state="issued")
    if currency != "all":
        rows = rows.filter_by(currency=currency)
    if not rows.first():
        abort(404, "No invoices match these filters.")
    rows = rows.order_by(Invoice.issue_date, Invoice.id)
    if extension == "zip":
        stream, mime = zip_stream(rows), "application/zip"
    else:
        stream, mime = csv_stream(rows, get_profile()["language"], today), "text/csv; charset=utf-8"
    suffix = f"_{focus}" if focus else ""
    name = f"invoices_{start}_{end}_{currency}{suffix}.{extension}"
    return Response(stream_with_context(stream), content_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Accel-Buffering": "no",
    })
