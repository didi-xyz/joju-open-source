"""Read-only, local answers. No model, prompt log, stored transcript or SQL from text."""

import re
import unicodedata
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from urllib.parse import urlsplit, urlunsplit

from flask import Blueprint, abort, request, session
from flask_login import current_user, login_required
from sqlalchemy import and_, func, or_

from . import projects, receipts
from .access import MODULES, can_access, membership, org_id, scoped
from .assistant_records import _state
from .chat_topics import GUIDES
from .expenses import expense_rows
from .extensions import db, limiter
from .finance import PRECISIONS, number
from .i18n import business_today, format_date, format_decimal, translate
from .models import BusinessProfile, Customer, Invoice, Payment, Product, Receipt, Refund
from .projects import Project, TimeEntry
from .reports import presets
from .services import status_fields
from .validation import object_data, text

bp = Blueprint("chat", __name__)
LIMIT = 5

# Match complete words in any of the four languages, independent of the UI language.
TOPICS = {
    "recurring": r"recurr\w*|wiederkehr\w*|aborechnung\w*|recurrent\w*|ricorrent\w*|automations?|automatisierung\w*",
    "reminder": r"remind\w*|mahn\w*|rappel\w*|sollecit\w*",
    "api": r"api|mcp|integration\w*|schnittstell\w*",
    "team": r"permissions?|invite\w*|berechtigung\w*|zugriff|einlad\w*|invit\w*|autorisations?|permessi",
    "email": r"e ?mails?|smtp|mailbox|postfach|messagerie|posta elettronica",
    "qr": r"qr\w*|iban|zahlschein",
    "settings": r"settings|einstellungen|parametres|impostazioni|tax\w*|mwst|steuer\w*|tva|iva|logo|prefix\w*|nummerierung|currency|wahrung|devise|valuta",
    "payroll": r"salary|salar\w*|payroll|payslips?|employee\w*|mitarbeit\w*|lohn\w*|paie|stipend\w*|dipendent\w*|bust[ae] paga",
    "statistics": r"reports?|export\w*|statisti\w*|stats|bericht\w*|rapport\w*|bilan\w*|profit\w*|gewinn",
    "quotes": r"quotes?|estimates?|offer\w*|angebot\w*|devis|preventiv\w*|signatur\w*|unterschrift\w*|firmare",
    "expenses": r"expenses?|spend|spent|ausgab\w*|kosten|ausgegeben|depens\w*|spes[aei]|costi",
    "receipts": r"receipts?|beleg\w*|quittung\w*|justificatif\w*|recus?|giustificativ\w*|ricevut\w*|ocr",
    "projects": r"projects?|projekt\w*|projet\w*|progett\w*|timer|hours?|zeiterfassung|stunden|heures?|ore|unbilled|timesheet\w*",
    "payments": r"payments?|received|collected|cash|income|einnahmen|zahlung\w*|eingegang\w*|paiement\w*|encaiss\w*|pagament\w*|incass\w*|camt|reconcil\w*",
    "products": r"products?|services?|artikel|produkt\w*|leistung\w*|produits?|articles?|prodott\w*|servizi",
    "invoices": r"invoices?|billed|rechnung(en)?|factures?|fattur[ae]|billing|bills?|umsatz|sales|revenue",
    "customers": r"customers?|klient\w*|kund\w*|clients?|client[ei]",
}
FILTERS = {
    "draft": r"drafts?|entwurfe?|brouillons?|bozz[ae]",
    "overdue": r"overdue|past due|late|uberfall\w*|ueberfaell\w*|retard|echues?|scadut\w*",
    "partial": r"partial\w*|teilbezahlt\w*|teilweise|teilzahlung\w*|partiel\w*|parzial\w*",
    "outstanding": r"outstanding|unpaid|not paid|haven t paid|owes?|owed|owing|unsettled|open|balance\w*|offen\w*|unbezahlt\w*|nicht bezahlt|aussteh\w*|schuldet|impaye\w*|non paye\w*|solde\w*|ouvert\w*|non pagat\w*|insolut\w*|apert\w*",
    "due": r"due|fallig\w*|echeance|scadenza",
    "paid": r"paid|bezahlt\w*|beglichen\w*|paye\w*|pagat\w*",
}

MONTHS = [
    "january januar janvier gennaio", "february februar fevrier febbraio", "march marz mars marzo",
    "april avril aprile", "may mai maggio", "june juni juin giugno", "july juli juillet luglio",
    "august aout agosto", "september septembre settembre", "october oktober octobre ottobre",
    "november novembre", "december dezember decembre dicembre",
]


def _link(path):
    """An old tab must never follow a record link into a newly selected company."""
    parts = urlsplit(path)
    query = (parts.query + "&" if parts.query else "") + f"workspace={org_id()}"
    return urlunsplit(parts._replace(query=query))


def _clean(s):
    letters = unicodedata.normalize("NFKD", s.casefold())
    return " ".join(re.findall(r"\w+", "".join(c for c in letters if not unicodedata.combining(c))))


class Question:
    def __init__(self, message, profile):
        self.lang = profile.get("language", "en")
        self.tr = partial(translate, self.lang)
        self.day = partial(format_date, pattern=profile.get("date_format"))
        self.today = business_today()
        # Names in quotes are filters, never commands or topic keywords.
        quoted = re.search(r'["“„«]([^"“”»]{1,100})["“”»]', message)
        self.name = quoted[1].strip() if quoted else ""
        self.message = message.replace(quoted[0], "") if quoted else message
        self.words = _clean(self.message)
        self.currency = next((code for code in PRECISIONS if self.has(code.lower())), None)
        self.period = self._period()

    def has(self, pattern):
        return bool(re.search(rf"\b(?:{pattern})\b", self.words))

    def _period(self):
        today = self.today
        ranges = presets(today)
        if self.has("today|heute|aujourd hui|oggi"):
            return today, today
        if self.has("yesterday|gestern|hier|ieri"):
            return (today - timedelta(days=1),) * 2
        if self.has("tomorrow|morgen|demain|domani"):
            return (today + timedelta(days=1),) * 2
        previous = self.has(r"last|previous|letzt\w*|vorig\w*|derni\w*|preced\w*|scors\w*|vergangen\w*")
        following = self.has(r"next|nachst\w*|prochain\w*|prossim\w*")
        if self.has("week|woche|semaine|settimana"):
            monday = today - timedelta(days=today.weekday())
            start = monday + timedelta(weeks=1 if following else -1 if previous else 0)
            return start, start + timedelta(days=6) if previous or following else today
        if self.has("month|monat|vormonat|mois|mese"):
            if following:
                start = today.replace(day=28) + timedelta(days=4)
                return start.replace(day=1), start.replace(day=monthrange(start.year, start.month)[1])
            return ranges["previous" if previous or self.has("vormonat") else "month"]
        if self.has("quarter|quartal|trimestre"):
            return ranges["lastquarter" if previous else "quarter"]
        if self.has("year|jahr|vorjahr|annee|an dernier|anno"):
            return ranges["lastyear" if previous or self.has("vorjahr") else "year"]
        # A document such as INV-2026 is a number, not a date filter.
        year = re.search(r"(?:^|\s)(20\d{2})(?=\s|$|[?.!])", self.message)
        for i, names in enumerate(MONTHS, 1):
            if self.has(names.replace(" ", "|")) and not (i == 5 and self.words.startswith("may i ")):
                y = int(year[1]) if year else today.year
                return date(y, i, 1), date(y, i, monthrange(y, i)[1])
        if year and self.has("in|for|im|en|nel|anno|pour|fur|per"):
            return date(int(year[1]), 1, 1), date(int(year[1]), 12, 31)
        return None

    def money(self, amount, code):
        return f"{code} {format_decimal(amount, code, self.lang)}"

    def answer(self, title, path, count, items, amounts=None, note=""):
        details = []
        if self.name:
            details.append(f"«{self.name}»")
        if self.period:
            details.append(" – ".join(dict.fromkeys(self.day(d) for d in self.period)))
        if note:
            details.append(note)
        if count > len(items):
            details.append(self.tr("Showing {n} of {total}", "{n} von {total} angezeigt",
                                   "{n} sur {total} affichés", "{n} di {total} mostrati").format(n=len(items), total=count))
        return {"title": title, "count": count, "note": " · ".join(details),
                "totals": [self.money(value, code) for code, value in sorted((amounts or {}).items())],
                "items": items, "href": _link(path)}

    def reply(self, profile):
        tr = self.tr
        if self.has(r"my (account|access|permissions|role)|what can i access|mein(e)? (konto|zugriff|rechte|rolle)|mon (compte|acces|role)|mes droits|mio (account|accesso|ruolo)|miei permessi"):
            roles = {
                "owner": tr("Administrator", "Administrator", "Administrateur", "Amministratore"),
                "editor": tr("Editor", "Bearbeitung", "Édition", "Modifica"),
                "viewer": tr("Read only", "Nur Lesen", "Lecture seule", "Sola lettura"),
            }
            return {"title": profile["name"], "note": roles[membership().role],
                    "items": [{"label": tr(*labels), "href": _link("/" + key)} for key, labels in MODULES.items()
                              if can_access(key) and (key != "payroll" or profile.get("country") == "CH")]}
        topic = next((key for key, pattern in TOPICS.items() if self.has(pattern)), None)
        states = [k for k, pattern in FILTERS.items() if self.has(pattern)]
        how = self.has(r"how (do|can|to|should)|where|help|wie (kann|erstelle|mache|geht|funktioniert)|wo|hilfe|comment|aide|ou puis|come|aiuto|dove|create|add|record|issue|erstell\w*|anlegen|erfass\w*|creer|creare|inserire|upload\w*|send|senden|envoyer|inviare")
        if topic == "recurring" and self.has(TOPICS["expenses"]):
            topic = "expenses"
        if not how and states and topic in (None, "customers", "payments", "invoices"):
            topic = "invoices"
        if topic is None and re.fullmatch(r"[\w\-./]*\d+", self.message):
            topic = "invoices"
        if topic is None:
            return {"note": tr(
                'Try “overdue invoices”, “payments last month” or “how do I create a quote?”. Put customer names in quotes.',
                'Versuche «überfällige Rechnungen», «Zahlungen letzten Monat» oder «Wie erstelle ich ein Angebot?». Setze Kundennamen in Anführungszeichen.',
                'Essayez « factures en retard », « paiements du mois dernier » ou « comment créer un devis ? ». Entourez les noms des clients de guillemets.',
                'Prova «fatture scadute», «pagamenti del mese scorso» o «come creare un preventivo?». Metti i nomi dei clienti tra virgolette.')}
        area, path, words = GUIDES[topic]
        owner = membership().role == "owner"
        if (not (owner if area == "owner" else can_access(area))
                or (area == "payroll" and profile.get("country") != "CH")
                or (session.get("demo_token") and topic in {"email", "team", "api"})):
            return {"note": tr("This area isn’t available with your current access.",
                               "Mit deinem Zugang ist dieser Bereich nicht verfügbar.",
                               "Votre accès actuel ne permet pas de consulter cette rubrique.",
                               "Il tuo accesso non consente di consultare questa sezione.")}
        if not how:
            # For common unquoted lookups, explicitly show the inferred name
            # in the answer. Quoting is always available for ambiguous names.
            if not self.name and not self.period:
                named = re.search(r"\b(?:for|from|für|von|pour|per|customer|kunde|client|cliente)\s+(.{2,100})$", self.message, re.IGNORECASE)
                if named:
                    candidate = named[1].strip(" ?.!")
                    if (any(c.isalpha() for c in candidate) and candidate.upper() not in PRECISIONS
                            and not any(re.search(rf"\b(?:{p})\b", _clean(candidate)) for p in (*TOPICS.values(), *FILTERS.values()))):
                        self.name = candidate
            if topic in ("invoices", "quotes"):
                return self.documents(topic, states)
            if topic in ("customers", "products", "receipts"):
                return self.directory(topic)
            if topic in ("payments", "expenses"):
                return self.cash(topic)
            if topic == "projects":
                return self.hours()
        return {"note": tr(*words), "href": _link(path)}

    def documents(self, topic, states):
        tr = self.tr
        quote = topic == "quotes"
        query = scoped(Invoice).filter(Invoice.kind == topic[:-1], Invoice.filing != "trash")
        if self.currency:
            query = query.filter_by(currency=self.currency)
        if self.name:
            query = query.filter(Invoice.customer["name"].as_string().icontains(self.name, autoescape=True))
        ref = re.search(r"\b(?:[^\W\d_]+[-./])?\d+(?:[-./]\d+)*\b", self.message)
        if self.period and ref and re.fullmatch(r"20\d{2}", ref[0]):
            ref = None
        if ref:
            query = query.filter(func.lower(Invoice.number) == ref[0].lower())
        state = states[0] if states else ""
        balance = not quote and state in {"partial", "overdue", "outstanding", "due"}
        title = tr(*MODULES[topic])
        path = f"/{topic}?filing=all"
        if self.currency:
            path += "&currency=" + self.currency
        if state == "draft":
            query = _state(query, topic, "draft")
            path += "&status=draft"
            title += " · " + tr("Drafts", "Entwürfe", "Brouillons", "Bozze")
        elif quote:
            decision = Invoice.options["quote_decision"].as_string()
            if self.has(r"accept\w*|angenomm\w*|accett\w*"):
                query = query.filter(Invoice.state == "issued", decision == "accepted")
                title += " · " + tr("Accepted", "Angenommen", "Acceptés", "Accettati")
            elif self.has(r"declin\w*|reject\w*|abgelehnt\w*|refus\w*|rifiutat\w*"):
                query = query.filter(Invoice.state == "issued", decision == "declined")
                title += " · " + tr("Declined", "Abgelehnt", "Refusés", "Rifiutati")
            elif self.has(r"pending|awaiting\w*|offen\w*|attente|attesa"):
                query = query.filter(Invoice.state == "issued", decision.is_(None), Invoice.due_date >= self.today)
                title += " · " + tr("Awaiting reply", "Antwort offen", "En attente de réponse", "In attesa di risposta")
        elif balance:
            title = tr("Outstanding balance", "Offener Betrag", "Solde à recevoir", "Saldo aperto")
            status = "outstanding" if state == "due" else state
            query = _state(query, topic, status)
            path += "&status=" + status
            if state == "overdue":
                title += " · " + tr("Overdue", "Überfällig", "En retard", "Scaduto")
                if self.period == (self.today, self.today):
                    self.period = None  # "overdue today" includes all past-due balances.
                if "partial" in states:
                    query = _state(query, topic, "partial")
            if "partial" in states:
                title += " · " + tr("Partially paid", "Teilbezahlt", "Partiellement payé", "Parzialmente pagato")
        elif state == "paid":
            query = _state(query, topic, "paid")
            title += " · " + tr("Paid", "Bezahlt", "Payées", "Pagate")
            path += "&status=paid"
        elif not ref:
            query = query.filter_by(state="issued")
            title = tr("Issued invoices", "Ausgestellte Rechnungen", "Factures émises", "Fatture emesse")
        if self.period:
            column = Invoice.due_date if balance else Invoice.issue_date
            query = query.filter(column.between(*self.period))
        value = Invoice.total - Invoice.credited + Invoice.reminder_fees
        if balance:
            value = value - Invoice.paid - Invoice.fees_paid
        grouped = query.with_entities(Invoice.currency, func.count(), func.sum(value)).group_by(Invoice.currency).all()
        sort = Invoice.due_date if balance else Invoice.issue_date.desc()
        items = []
        for doc in query.order_by(sort, Invoice.id.desc()).limit(LIMIT):
            fields = status_fields(doc, self.today)
            labels = [self.day(doc.due_date if balance else doc.issue_date)]
            if fields["is_overdue"]:
                labels.append(tr("Overdue", "Überfällig", "En retard", "Scaduta"))
            if fields["payment_state"] == "partial":
                labels.append(tr("Partially paid", "Teilbezahlt", "Partiellement payée", "Parzialmente pagata"))
            if fields["payment_state"] == "paid":
                labels.append(tr("Paid", "Bezahlt", "Payée", "Pagata"))
            if doc.state == "draft":
                labels.append(tr("Draft", "Entwurf", "Brouillon", "Bozza"))
            if doc.state == "cancelled":
                labels.append(tr("Cancelled", "Storniert", "Annulée", "Annullata"))
            if quote and doc.state == "issued":
                if doc.options.get("quote_decision") == "accepted":
                    labels.append(tr("Accepted", "Angenommen", "Accepté", "Accettato"))
                elif doc.options.get("quote_decision") == "declined":
                    labels.append(tr("Declined", "Abgelehnt", "Refusé", "Rifiutato"))
                elif doc.due_date < self.today:
                    labels.append(tr("Expired", "Abgelaufen", "Expiré", "Scaduto"))
                else:
                    labels.append(tr("Awaiting reply", "Antwort offen", "En attente de réponse", "In attesa di risposta"))
            if not balance and fields["payment_state"] in {"partial", "open"}:
                labels.append(tr("Due", "Offen", "Solde", "Saldo") + " " + self.money(doc.balance, doc.currency))
            items.append({"label": " · ".join(filter(None, [doc.number, (doc.customer or {}).get("name")])),
                          "note": " · ".join(labels), "value": self.money(doc.balance if balance else doc.total_due, doc.currency),
                          "href": _link(f"/invoices/{doc.id}")})
        note = tr("By due date", "Nach Fälligkeit", "Par échéance", "Per scadenza") if balance else tr(
            "By issue date", "Nach Rechnungsdatum", "Par date d’émission", "Per data di emissione")
        return self.answer(title, path, sum(row[1] for row in grouped), items,
                           {c: total for c, _, total in grouped} if not (ref or quote) else None, note)

    def cash(self, topic):
        tr = self.tr
        self.period = self.period or presets(self.today)["month"]
        totals = defaultdict(Decimal)
        items = []
        if topic == "expenses":
            title = tr("Expenses excluding payroll", "Ausgaben ohne Löhne", "Dépenses hors salaires", "Spese esclusi i salari")
            rows = expense_rows(*self.period, self.currency)
            if self.name:
                rows = [r for r in rows if _clean(self.name) in _clean(r.label + " " + r.supplier)]
            for row in rows:
                totals[row.currency] += row.amount
            count = len(rows)
            for row in reversed(rows[-LIMIT:]):
                items.append({"label": row.label, "note": self.day(row.day), "value": self.money(row.amount, row.currency)})
        else:
            title = tr("Net payments received", "Nettozahlungseingänge", "Encaissements nets", "Incassi netti")
            # Payment reversals are signed. Refunds have their own payout date.
            # Keep separate entries even when two amounts and dates coincide.
            def movements(model, amount):
                return db.select(model.invoice_id, model.date, model.created_at, model.id,
                                 amount.label("amount")).where(
                    model.organization_id == org_id(), model.date.between(*self.period))

            cash = movements(Payment, Payment.amount).union_all(movements(Refund, -Refund.amount)).subquery()
            query = scoped(Invoice).filter_by(kind="invoice").join(cash, cash.c.invoice_id == Invoice.id)
            if self.name:
                query = query.filter(Invoice.customer["name"].as_string().icontains(self.name, autoescape=True))
            if self.currency:
                query = query.filter(Invoice.currency == self.currency)
            count = 0
            for code, n, amount in query.with_entities(
                    Invoice.currency, func.count(), func.sum(cash.c.amount)).group_by(Invoice.currency):
                totals[code] = amount
                count += n
            recent = query.with_entities(Invoice.number, Invoice.currency, cash.c.date, cash.c.amount)
            latest = recent.order_by(cash.c.date.desc(), cash.c.created_at.desc(), cash.c.id.desc()).limit(LIMIT)
            for label, code, day, amount in latest:
                items.append({"label": label, "note": self.day(day), "value": self.money(amount, code)})
        return self.answer(title, "/" + topic, count, items, totals)

    def directory(self, topic):
        title = self.tr(*MODULES[topic])
        if topic == "receipts":
            query = receipts.visible().filter_by(archived=False)
            if self.period:
                start, end = self.period
                window = Receipt.day.between(start, end)
                if start.day == 1 and start != end:
                    window = or_(window, and_(Receipt.day.is_(None),
                        Receipt.period.between(start.isoformat()[:7], end.isoformat()[:7])))
                query = query.filter(window)
            if self.currency:
                query = query.filter_by(currency=self.currency)
            if self.has(r"unfiled|unassigned|unsorted|nicht abgelegt|ungeord\w*|non class\w*|da archiviare"):
                query = query.filter(Receipt.period.is_(None))
            column = Receipt.merchant
            query = query.order_by(Receipt.id.desc())
        else:
            model = Customer if topic == "customers" else Product
            query = scoped(model).filter_by(archived=False).order_by(model.name, model.id)
            column = model.name
            self.period = None
        if self.name:
            query = query.filter(column.icontains(self.name, autoescape=True))
        items = []
        for row in query.limit(LIMIT):
            if topic == "customers":
                items.append({"label": row.name, "note": row.city, "href": _link(f"/customers/{row.id}")})
            elif topic == "products":
                items.append({"label": row.name, "note": row.unit, "value": number(row.price)})
            else:
                value = self.money(row.amount, row.currency) if row.currency in PRECISIONS and row.amount is not None else ""
                items.append({"label": row.merchant or row.filename, "note": self.day(row.day) if row.day else row.period, "value": value})
        return self.answer(title, "/" + topic, query.order_by(None).count(), items)

    def hours(self):
        tr = self.tr
        self.period = self.period or presets(self.today)["month"]
        query = projects._visible().join(Project, TimeEntry.project_id == Project.id).filter(
            Project.organization_id == org_id(), TimeEntry.seconds.is_not(None), TimeEntry.day.between(*self.period))
        if self.name:
            query = query.filter(Project.name.icontains(self.name, autoescape=True))
        if self.has(r"my|i log\w*|meine|ich|mes|mie"):
            query = query.filter(TimeEntry.user_id == current_user.id)
        if self.has(r"unbilled|nicht verrechnet\w*|non facture\w*|da fatturare"):
            query = query.filter(TimeEntry.billable.is_(True), TimeEntry.invoice_id.is_(None))
            title = tr("Unbilled hours", "Unverrechnete Stunden", "Heures à facturer", "Ore da fatturare")
        else:
            title = tr("Recorded hours", "Erfasste Stunden", "Heures saisies", "Ore registrate")
        total = func.sum(TimeEntry.seconds)
        groups = query.with_entities(Project.name, total).group_by(Project.id, Project.name)
        seconds = query.with_entities(total).scalar() or 0

        def duration(value):
            h, rest = divmod(value, 3600)
            m, s = divmod(rest, 60)
            return f"{h}:{m:02d}:{s:02d}"

        items = [{"label": label, "value": duration(n)} for label, n in groups.order_by(total.desc(), Project.id).limit(LIMIT)]
        return self.answer(f"{title} · {duration(seconds)}", "/projects", groups.count(), items)


@bp.post("/api/chat")
@login_required
@limiter.limit("30 per minute", key_func=lambda: current_user.get_id())
def ask():
    # POST keeps free text out of URL history and access logs. Session and CSRF
    # checks apply even in the public trial. Never use a bearer key in this path.
    if request.headers.get("Authorization") or not request.headers.get("X-Joju-Workspace"):
        abort(403)
    data = object_data(request.get_json())
    if set(data) != {"question"}:
        abort(422)
    question = text(data["question"], "question", required=True, maximum=300)
    profile = scoped(BusinessProfile).one().details
    return Question(question, profile).reply(profile)
