"""Management figures by document date, kept separate from cash and tax returns."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from io import BytesIO

import xlsxwriter
from babel.dates import format_date as month_name
from flask import render_template
from sqlalchemy.orm import load_only, selectinload

from .access import can_access, org_id, scoped
from .finance import PRECISIONS, calculate, number
from .i18n import LOCALES, business_today, format_date, format_decimal, translate
from .models import CreditNote, Invoice, InvoiceItem, InvoiceReminder
from .rendering import print_fonts


def labels(language):
    t = partial(translate, language)
    return {
        "title": t("Income & expenses", "Ertrag & Aufwand", "Produits et charges", "Ricavi e costi"),
        "report": t("Management report", "Betriebsübersicht", "Rapport de gestion", "Rapporto di gestione"),
        "revenue": t("Income", "Ertrag", "Produits", "Ricavi"),
        "cost": t("Expenses", "Aufwand", "Charges", "Costi"),
        "result": t("Difference", "Differenz", "Différence", "Differenza"),
        "sales": t("Sales", "Umsatz", "Ventes", "Vendite"),
        "credits": t("Credit notes", "Gutschriften", "Avoirs", "Note di credito"),
        "fees": t("Reminder fees", "Mahngebühren", "Frais de rappel", "Spese di sollecito"),
        "payroll": t("Payroll costs", "Personalaufwand", "Charges de personnel", "Costi del personale"),
        "categories": t("Expense categories", "Aufwandsarten", "Charges par catégorie", "Costi per categoria"),
        "category": t("Category", "Kategorie", "Catégorie", "Categoria"),
        "month": t("Month", "Monat", "Mois", "Mese"),
        "months": t("Monthly totals", "Monatsübersicht", "Totaux mensuels", "Totali mensili"),
        "amounts": t("Recorded amounts", "Erfasste Beträge", "Montants enregistrés", "Importi registrati"),
        "taxes": t("Invoice taxes", "Rechnungssteuern", "Taxes facturées", "Imposte fatturate"),
        "tax_name": t("Tax name", "Steuername", "Nom de la taxe", "Nome dell’imposta"),
        "rate": t("Rate", "Satz", "Taux", "Aliquota"),
        "gross": t("Gross", "Brutto", "Brut", "Lordo"),
        "tax": t("Tax", "Steuer", "Taxe", "Imposta"),
        "net": t("Net", "Netto", "Net", "Netto"),
        "total": t("Total", "Total", "Total", "Totale"),
        "entries": t("Entries", "Positionen", "Écritures", "Movimenti"),
        "day": t("Date", "Datum", "Date", "Data"),
        "source": t("Reference", "Referenz", "Référence", "Riferimento"),
        "party": t("Customer or supplier", "Kunde oder Lieferant", "Client ou fournisseur", "Cliente o fornitore"),
        "description": t("Description", "Beschreibung", "Description", "Descrizione"),
        "type": t("Type", "Art", "Type", "Tipo"),
        "receipt": t("Receipt", "Beleg", "Justificatif", "Giustificativo"),
        "scope": t(
            "Net of recorded taxes. Invoices and reminder fees count on their issue dates. Only receipts recorded as expenses count.",
            "Netto nach erfassten Steuern. Rechnungen und Mahngebühren zählen ab Ausstellungsdatum, Belege nur als erfasste Ausgaben.",
            "Montants nets des taxes saisies. Factures et frais de rappel à la date d’émission. Seuls les justificatifs saisis en charges sont inclus.",
            "Importi al netto delle imposte registrate. Fatture e solleciti alla data di emissione. Sono incluse solo le ricevute registrate come spese."),
        "included": t(
            "Payroll at month-end includes gross pay, employer contributions and reimbursements.",
            "Personalaufwand per Monatsende umfasst Bruttolohn, Arbeitgeberbeiträge und Spesenersatz.",
            "En fin de mois, les charges de personnel incluent salaires bruts, cotisations patronales et frais remboursés.",
            "A fine mese i costi del personale comprendono salari lordi, contributi del datore di lavoro e rimborsi."),
        "excluded": t(
            "Payroll excluded for this access level.", "Personalaufwand ist mit diesen Rechten ausgeschlossen.",
            "Charges de personnel exclues avec ces droits d’accès.", "Costi del personale esclusi per questo livello di accesso."),
        "missing_vat": t(
            "Expenses without a recorded VAT amount count at their full cost.",
            "Ausgaben ohne erfassten MWST-Betrag gehen zum vollen Betrag ein.",
            "Les dépenses sans montant de TVA saisi sont comptées en totalité.",
            "Le spese senza un importo IVA registrato sono conteggiate per intero."),
        "forecast": t(
            "The period includes future dates. Recurring expenses include scheduled amounts.",
            "Der Zeitraum reicht in die Zukunft. Geplante wiederkehrende Ausgaben sind enthalten.",
            "La période inclut des dates futures et les charges récurrentes prévues.",
            "Il periodo include date future e spese ricorrenti previste."),
        "notice": t(
            "For internal use. Tax deductibility and VAT due require separate review.",
            "Zur internen Auswertung. Vorsteuerabzug und geschuldete MWST separat prüfen.",
            "Usage interne. Vérifiez séparément la déduction de l’impôt préalable et la TVA due.",
            "Per uso interno. Verifica separatamente la deducibilità dell’imposta precedente e l’IVA dovuta."),
    }


@dataclass(frozen=True, slots=True)
class Entry:
    day: date
    income: bool
    category: str
    reference: str
    description: str
    party: str
    gross: Decimal
    tax: Decimal | None
    receipt_id: int | None = None

    @property
    def net(self):
        return self.gross - (self.tax or Decimal(0))


@dataclass
class Amount:
    gross: Decimal = Decimal(0)
    tax: Decimal = Decimal(0)

    @property
    def net(self):
        return self.gross - self.tax

    def add(self, row):
        self.gross += row.gross
        self.tax += row.tax or Decimal(0)


@dataclass
class Month:
    label: str
    income: Decimal = Decimal(0)
    costs: Decimal = Decimal(0)

    @property
    def result(self):
        return self.income - self.costs


def _sales(start, end, currency, words, tax_totals):
    # Use the frozen invoice lines and the same tax/discount rounding as its PDF.
    # Do not pull attachments, history, bank payments or customer addresses.
    oid = org_id()
    issued = scoped(Invoice).filter_by(kind="invoice", state="issued", currency=currency)
    docs = issued.filter(Invoice.issue_date.between(start, end)).options(
        load_only(Invoice.issue_date, Invoice.number, Invoice.customer, Invoice.total,
                  Invoice.discount, Invoice.shipping, Invoice.options),
        selectinload(Invoice.items.and_(InvoiceItem.organization_id == oid)).load_only(
            InvoiceItem.quantity, InvoiceItem.price, InvoiceItem.tax, InvoiceItem.taxes, InvoiceItem.discount),
    )
    for doc in docs.order_by(Invoice.id).yield_per(200):
        totals = calculate({
            **doc.options, "currency": currency, "shipping": number(doc.shipping), "discount": number(doc.discount),
            "items": [{"quantity": number(line.quantity), "price": number(line.price), "discount": number(line.discount),
                       "tax": number(line.tax), "taxes": line.taxes} for line in doc.items],
        })
        for tax in totals["taxes"]:
            if Decimal(tax["rate"]):
                tax_totals[tax.get("name") or words["tax"], Decimal(tax["rate"])] += Decimal(tax["amount"])
        yield Entry(doc.issue_date, True, words["sales"], doc.number, doc.options.get("title", ""),
                    (doc.customer or {}).get("name", ""), doc.total, Decimal(totals["tax"]))

    # Credits belong to their own accounting period, even for prior-year sales.
    # Refunds affect cash only. Never deduct the same credit twice.
    credits = issued.join(CreditNote, CreditNote.invoice_id == Invoice.id).filter(
        CreditNote.organization_id == oid, CreditNote.date.between(start, end)
    ).with_entities(CreditNote.date, CreditNote.number, Invoice.number, Invoice.customer["name"].as_string(),
                    CreditNote.amount, CreditNote.tax, CreditNote.taxes, CreditNote.reason)
    for day, ref, original, customer, gross, vat, taxes, reason in credits.order_by(CreditNote.id).yield_per(500):
        for tax in taxes:
            if Decimal(tax["rate"]):
                tax_totals[tax.get("name") or words["tax"], Decimal(tax["rate"])] -= Decimal(tax["amount"])
        yield Entry(day, True, words["credits"], ref, f"{original} · {reason}", customer or "", -gross, -vat)

    # The original invoice total excludes fees. Only the new fee on each letter
    # belongs to this period, even if the underlying sale was in another year.
    charges = issued.join(InvoiceReminder, InvoiceReminder.invoice_id == Invoice.id).filter(
        InvoiceReminder.organization_id == oid, InvoiceReminder.issued_on.between(start, end), InvoiceReminder.fee > 0
    ).with_entities(InvoiceReminder.issued_on, Invoice.number, InvoiceReminder.title,
                    Invoice.customer["name"].as_string(), InvoiceReminder.fee)
    for day, ref, title, customer, fee in charges.order_by(InvoiceReminder.id).yield_per(500):
        yield Entry(day, True, words["fees"], ref, title, customer or "", fee, Decimal(0))


def _months(start, end, language):
    first, last = start.year * 12 + start.month - 1, end.year * 12 + end.month - 1
    for value in range(first, last + 1):
        year, month = divmod(value, 12)
        day = date(year, month + 1, 1)
        yield day, Month(month_name(day, "MMM yyyy", locale=LOCALES[language]))


def business_data(start, end, currency, profile):
    """One bounded data set drives the web view, PDF and machine-readable workbook."""
    from .expenses import expense_rows, category_label

    language = profile["language"]
    words = labels(language)
    if (end - start).days >= 3660:
        raise ValueError(translate(language, "Choose a period of up to ten years.",
                                   "Wähle höchstens zehn Jahre.", "Choisissez dix ans au maximum.",
                                   "Seleziona un periodo massimo di dieci anni."))
    months = dict(_months(start, end, language))
    taxes = defaultdict(Decimal)
    groups = defaultdict(Amount)
    sales, costs = Amount(), Amount()
    today = business_today()
    notes = [words["scope"]]
    entries = []
    for sale in _sales(start, end, currency, words, taxes):
        if len(entries) >= 50_000:
            raise ValueError(translate(language, "Choose a shorter period.", "Wähle einen kürzeren Zeitraum.",
                                       "Choisissez une période plus courte.", "Seleziona un periodo più breve."))
        entries.append(sale)
    for row in expense_rows(start, end, currency):
        entries.append(Entry(row.day, False, category_label(row.category, language), f"#{row.id}",
                             row.label, row.supplier, row.amount, row.vat, row.receipt_id))
    if any(e.tax is None for e in entries):
        notes.append(words["missing_vat"])
    if currency == "CHF":
        if can_access("payroll"):
            from .payroll import payroll_costs
            for day, amount in payroll_costs(start, end, currency).items():
                entries.append(Entry(day, False, words["payroll"], day.strftime("%Y-%m"),
                                     "", "", amount, Decimal(0)))
            notes.append(words["included"])
        else:
            notes.append(words["excluded"])
    if end > today:
        notes.append(words["forecast"])
    notes.append(words["notice"])
    entries.sort(key=lambda x: x.day)
    for entry in entries:
        month = months[entry.day.replace(day=1)]
        if entry.income:
            sales.add(entry)
            month.income += entry.net
        else:
            costs.add(entry)
            groups[entry.category].add(entry)
            month.costs += entry.net

    return {
        "w": words, "currency": currency, "company": profile["name"], "notes": notes,
        "day": partial(format_date, pattern=profile["date_format"]), "start": start, "end": end,
        "language": language, "money": partial(format_decimal, currency=currency, language=language),
        "income": sales, "costs": costs, "result": sales.net - costs.net,
        "categories": sorted(groups.items(), key=lambda pair: (-pair[1].net, pair[0])),
        "months": list(months.values()), "entries": entries,
        "taxes": [(name, number(rate), value) for (name, rate), value in sorted(taxes.items())],
    }


def business_pdf(report):
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    markup = render_template("documents/business_report.html", r=report, styles=print_fonts())
    return HTML(string=markup, url_fetcher=URLFetcher(allowed_protocols={"data"}, allow_redirects=False,
                                                     fail_on_errors=True)).write_pdf()


def business_workbook(r):
    """Export the summary and underlying entries. Workspace text is always literal."""
    w = r["w"]
    output = BytesIO()
    digits = PRECISIONS[r["currency"]]
    amount = "#,##0" + ("." + "0" * digits if digits else "")
    period = f'{r["currency"]}    ·    {r["day"](r["start"])} – {r["day"](r["end"])}    ·    {r["company"]}'
    with xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_formulas": False,
                                       "strings_to_numbers": False, "strings_to_urls": False}) as book:
        book.set_properties({"title": w["report"]})
        base = {"valign": "vcenter", "indent": 1, "font_color": "#162F32"}
        title = book.add_format({**base, "bold": True, "font_size": 16, "font_color": "#086353"})
        note = book.add_format({**base, "font_size": 10, "font_color": "#496562", "text_wrap": True})
        heading = book.add_format({**base, "bold": True, "font_color": "#FFFFFF", "bg_color": "#086353"})
        bands = []
        for fill in ("#FFFFFF", "#EFF6F3"):
            bands.append({kind: book.add_format({**base, "bg_color": fill, "num_format": fmt,
                                                 "text_wrap": kind is str})
                          for kind, fmt in [(str, "@"), (date, "yyyy-mm-dd"), (Decimal, amount)]})

        def table(label, keys, widths, rows):
            sheet = book.add_worksheet(label)
            sheet.set_tab_color("#086353")
            sheet.hide_gridlines(2)
            sheet.freeze_panes(4, 1)
            sheet.set_paper(9)
            sheet.set_landscape()
            sheet.fit_to_pages(1, 0)
            sheet.repeat_rows(0, 3)
            sheet.set_row(0, 34)
            sheet.set_row(1, 32)
            sheet.set_row(3, 25)
            last_col = len(keys) - 1
            sheet.merge_range(0, 0, 0, last_col, label, title)
            sheet.merge_range(1, 0, 1, last_col, period, note)
            for col, (key, width) in enumerate(zip(keys, widths)):
                sheet.set_column(col, col, max(width, len(w[key]) + 6))
                sheet.write_string(3, col, w[key], heading)
            last = 3
            for last, row in enumerate(rows, 4):
                sheet.set_row(last, 29 if label == w["entries"] else 24)
                band = bands[last % 2]
                for col, value in enumerate(row):
                    if value is None:
                        sheet.write_blank(last, col, None, band[str])
                    elif isinstance(value, date) and value.year >= 1900:
                        sheet.write_datetime(last, col, value, band[date])
                    elif isinstance(value, Decimal):
                        sheet.write_number(last, col, value, band[Decimal])
                    else:
                        sheet.write_string(last, col, str(value), band[str])
            if label != w["report"] and last > 3:
                sheet.autofilter(3, 0, last, last_col)
            return sheet

        totals = [(w[key], group.gross, group.tax, group.net)
                  for key, group in (("revenue", r["income"]), ("cost", r["costs"]))]
        totals.append((w["result"], None, None, r["result"]))
        summary = table(w["report"], ("type", "gross", "tax", "net"), (30, 22, 22, 22), totals)
        for row, text in enumerate(r["notes"], 8):
            summary.set_row(row, 34)
            summary.merge_range(row, 0, row, 3, text, note)
        table(w["months"], ("month", "revenue", "cost", "result"), (24, 22, 22, 22),
              ((m.label, m.income, m.costs, m.result) for m in r["months"]))
        table(w["categories"], ("category", "gross", "tax", "net"), (36, 22, 22, 22),
              ((name, g.gross, g.tax, g.net) for name, g in r["categories"]))
        table(w["taxes"], ("tax_name", "rate", "tax"), (36, 21, 22),
              ((name, rate + "%", value) for name, rate, value in r["taxes"]))
        table(w["entries"], ("day", "source", "type", "category", "description", "party", "receipt", "gross", "tax", "net"),
              (17, 20, 16, 24, 34, 31, 15, 20, 20, 20),
              ((e.day, e.reference, w["revenue" if e.income else "cost"], e.category, e.description,
                e.party, e.receipt_id, e.gross, e.tax, e.net) for e in r["entries"]))
    return output.getvalue()
