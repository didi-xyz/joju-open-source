"""Customer-facing copy shared by the company mailbox and local mail drafts."""

from datetime import date, timedelta
from decimal import Decimal
import re

from .i18n import business_today, document_title, format_date, format_decimal, translate
from .validation import text

TEMPLATE_FIELD = re.compile(r"{(\w+)}")


def message_text(defaults, edits):
    """Apply explicit composer edits as literal text, never as more template fields."""
    subject = edits.get("subject", defaults["subject"])
    if isinstance(subject, str) and re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", subject):
        raise ValueError("Use a single line for the subject.")
    return {
        "subject": text(subject, "subject", maximum=240, required=True),
        "body": text(edits.get("body", defaults["body"]), "body", maximum=6000, required=True),
    }


def _invoice(lang, *, balance, total, fees, overdue):
    if balance <= 0:
        return translate(lang,
            "Attached is invoice {number} for your records. There is no outstanding balance.",
            "Im Anhang finden Sie die Rechnung {number} für Ihre Unterlagen. Es ist kein Betrag mehr offen.",
            "Vous trouverez ci-joint la facture {number} pour vos dossiers. Le solde est nul.",
            "in allegato trova la fattura {number} per il suo archivio. Non resta nulla da pagare.")

    intro = translate(lang,
        "We’ve attached invoice {number}.",
        "Im Anhang finden Sie unsere Rechnung {number}.",
        "Vous trouverez ci-joint notre facture {number}.",
        "in allegato trova la nostra fattura {number}.")
    if fees:
        # The original invoice PDF does not include subsequent reminder fees.
        payment = translate(lang,
            "The current balance, including reminder fees, is {balance}.",
            "Der offene Betrag einschliesslich Mahngebühren beträgt {balance}.",
            "Le solde actuel, frais de rappel compris, est de {balance}.",
            "Il saldo attuale, incluse le spese di sollecito, è di {balance}.")
    elif overdue:
        payment = translate(lang,
            "Payment was due on {due}. The outstanding balance is {balance}.",
            "Die Rechnung war am {due} fällig. Noch offen sind {balance}.",
            "La facture est arrivée à échéance le {due}. Le solde dû est de {balance}.",
            "La fattura è scaduta il {due}. Il saldo da pagare è di {balance}.")
    elif balance < total:
        payment = translate(lang,
            "Thank you for your payment. The remaining balance of {balance} is due by {due}.",
            "Vielen Dank für Ihre Teilzahlung. Bitte begleichen Sie den Restbetrag von {balance} bis zum {due}.",
            "Merci pour votre versement. Le solde de {balance} est à régler d’ici au {due}.",
            "Grazie per il pagamento parziale. Il saldo di {balance} è da versare entro il {due}.")
    else:
        payment = translate(lang,
            "Please pay {balance} by {due}.",
            "Bitte begleichen Sie den Betrag von {balance} bis zum {due}.",
            "Merci de régler le montant de {balance} d’ici au {due}.",
            "La preghiamo di versare {balance} entro il {due}.")
    return intro + " " + payment


def _quote(lang, decision, expired):
    if decision in ("accepted", "declined"):
        return translate(lang,
            "We’ve attached a copy of quote {number} for your records.",
            "Im Anhang finden Sie das Angebot {number} für Ihre Unterlagen.",
            "Vous trouverez ci-joint une copie du devis {number} pour vos dossiers.",
            "in allegato trova una copia del preventivo {number} per il suo archivio.")
    if expired:
        return translate(lang,
            "The attached quote {number} expired on {due}. Reply to this email if you’d like an updated quote.",
            "Das beiliegende Angebot {number} war bis zum {due} gültig. Auf Wunsch aktualisieren wir es gerne.",
            "Le devis {number} ci-joint a expiré le {due}. Nous pouvons vous envoyer un nouveau devis sur demande.",
            "il preventivo {number} in allegato è scaduto il {due}. Su richiesta possiamo aggiornarlo.")
    return translate(lang,
        "Our quote {number} for {total} is attached. It’s valid until {due}.\n\n"
        "If you have questions or would like any changes, just reply to this email.",
        "Im Anhang finden Sie unser Angebot {number} über {total}. Es ist bis zum {due} gültig.\n\n"
        "Bei Fragen oder Änderungswünschen melden Sie sich gerne bei uns.",
        "Vous trouverez ci-joint notre devis {number} de {total}, valable jusqu’au {due}.\n\n"
        "Pour toute question ou demande de modification, vous pouvez répondre à cet e-mail.",
        "in allegato trova il nostro preventivo {number} di {total}, valido fino al {due}.\n\n"
        "Per domande o modifiche può rispondere a questa e-mail.")


def _copy(doc, row, template):
    lang, currency = doc["language"], doc["currency"]
    totals = doc["totals"]
    total = Decimal(totals.get("invoice_total", totals["total"]))
    balance = Decimal((row or {}).get("balance", totals["balance"]))
    due = (row or doc)["due_date"]
    if isinstance(due, str):
        due = date.fromisoformat(due)
    fields = {
        "title": (row or doc)["title"] or document_title(doc["kind"], lang),
        "number": doc["number"], "company": doc["business"]["name"],
        "customer": (doc.get("customer") or {}).get("name", ""),
        "due": format_date(due, doc.get("date_format")),
        "total": currency + " " + format_decimal(total, currency, lang),
        "balance": currency + " " + format_decimal(balance, currency, lang),
    }

    def expand(value):
        # Substitute once. Braces in a customer's name or a note are literal text.
        return TEMPLATE_FIELD.sub(lambda m: fields.get(m[1], m[0]), value)

    draft = doc.get("state") == "draft"
    label = "{title} {number}"
    if draft:
        label = translate(lang, "Draft", "Entwurf", "Brouillon", "Bozza") + " · " + label
    if not row and fields["company"]:
        label += " · {company}"
    subject = expand(template.get("subject") or label)
    subject = " ".join(subject.split())[:240].rstrip()
    if template.get("body"):
        body = expand(template["body"])
    elif row:
        # The saved letter may have been edited. Keep the exact text and supply
        # the figures that appear above it on the attached PDF.
        summary = translate(lang,
            "Invoice {number} · Balance {balance} · Due {due}",
            "Rechnung {number} · Offen {balance} · Zahlungsfrist {due}",
            "Facture {number} · Solde {balance} · Échéance {due}",
            "Fattura {number} · Saldo {balance} · Scadenza {due}")
        body = expand(summary) + "\n\n" + row["body"] + "\n" + fields["company"]
    else:
        if draft:
            note = translate(lang,
                "We’ve attached a draft for your review. Please let us know if anything needs to change.",
                "Im Anhang finden Sie den Entwurf zur Prüfung. Bitte teilen Sie uns allfällige Änderungen mit.",
                "Vous trouverez ci-joint une première version pour relecture. Merci de nous signaler toute modification.",
                "in allegato trova una bozza da verificare. La preghiamo di segnalarci eventuali modifiche.")
        elif doc["kind"] == "quote":
            note = _quote(lang, doc.get("quote_decision"), due < business_today())
        else:
            note = _invoice(lang, balance=balance, total=total, fees=Decimal(totals.get("reminder_fees", 0)),
                            overdue=due < business_today())
        hello = translate(lang, "Hello,", "Guten Tag", "Bonjour,", "Buongiorno,")
        closing = translate(lang, "Kind regards,", "Freundliche Grüsse", "Meilleures salutations,", "Cordiali saluti,")
        body = f"{hello}\n\n{expand(note)}\n\n{closing}\n{fields['company']}".rstrip()
    return {"subject": subject, "body": body}, fields


def compose_document(doc, row=None, *, template=None):
    """Accept a stored document or the validated, stateless guest payload."""
    if not isinstance(doc, dict):
        doc = {
            **doc.options, "kind": doc.kind, "state": doc.state, "number": doc.number, "currency": doc.currency,
            "business": doc.business, "customer": doc.customer, "due_date": doc.due_date,
            "totals": {"total": doc.total, "balance": doc.balance, "reminder_fees": doc.reminder_fees},
        }
    if row is not None and not isinstance(row, dict):
        row = {"title": row.title, "body": row.body, "due_date": row.due_date}
    message, _ = _copy(doc, row, template or {})
    return message


def example_message(kind, lang, company, currency="CHF", date_format=None):
    """Show how the templates read without looking up any customer's data."""
    from .reminders import _LETTERS

    quote = kind == "quote"
    due = business_today() + timedelta(days=10 if kind == "reminder" else 30)
    doc = {
        "language": lang, "currency": currency, "date_format": date_format, "due_date": due,
        "kind": kind, "number": "2042" if quote else "1042", "title": document_title(kind, lang),
        "business": {"name": company}, "customer": {"name": "Alpina AG"},
        "totals": {"total": 850, "balance": 350 if kind == "reminder" else 850},
    }
    row = None
    if kind == "reminder":
        title, body = _LETTERS[lang][0]
        row = {"title": title, "body": body, "due_date": due}
    message, fields = _copy(doc, row, {})
    return {**message, "fields": fields}
