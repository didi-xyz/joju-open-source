"""Build a side-effect-free settlement plan before applying it under row locks."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
from itertools import batched
import json

from flask import abort
from sqlalchemy import or_
from stdnum import iban

from .access import org_id, scoped
from .extensions import db
from .finance import PRECISIONS
from .i18n import business_today
from .models import BankIdentifier, BankPosting, Invoice, Payment
from .payment_service import register_payment


def _hash(*parts):
    return sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _money(value, currency):
    return format(value, f".{PRECISIONS[currency]}f")


@dataclass
class Credit:
    """A persisted payment or an earlier credit in the current statement."""
    invoice_id: int
    booked_on: date
    gross: Decimal
    amount: Decimal
    reference: str
    payment: Payment | None = None
    reversed: bool = False


@dataclass
class Selection:
    index: int
    credit: Credit
    keys: set[str]
    fingerprint: str
    payment: Payment | None = None


class Review:
    def __init__(self, statement, choices, accounts):
        self.rows = []
        self.selected = []
        self.versions = {}
        self.by_reference = defaultdict(list)
        self.credits = {}
        self.identifiers = set()
        self.fingerprints = set()
        self.accounts = accounts
        self.statement = replace(statement, transactions=self._ordered(statement.transactions))
        self.today = business_today()
        self._previous()
        self._invoices(accounts)
        self._existing_payments()
        self.balances = {doc.id: doc.balance for doc in self.docs.values()}
        for i, tx in enumerate(self.statement.transactions):
            self.rows.append(self._assess(i, tx, choices.get(i)))

    @staticmethod
    def _ordered(transactions):
        # Statements can be newest first. Preserve the bank's order within a
        # day except where a return appears before its own same-day credit.
        ordered = sorted(transactions, key=lambda t: t.booked_on)
        positions = {}
        for i, tx in enumerate(ordered):
            if not tx.reversal:
                for key in tx.identifiers:
                    positions.setdefault((tx.booked_on, key), i)

        def position(pair):
            i, tx = pair
            if not tx.reversal:
                return i, 0
            linked = (positions.get((tx.booked_on, key), i) for key in tx.original_ids or tx.identifiers)
            return max(i, max(linked, default=i)), 1

        return [tx for _, tx in sorted(enumerate(ordered), key=position)]

    def _keys(self, tx):
        # Bank IDs are unique on the receiving account, never globally. A return
        # may repeat its original credit's ID, so direction is part of the key.
        # Link both aliases so switching to a QR-IBAN for the same account
        # cannot turn a previously reported credit into a fresh payment.
        keys = {_hash(account, tx.reversal, value) for account in self.accounts for value in tx.identifiers}
        fingerprint = _hash(self.statement.iban, tx.reversal, tx.booked_on.isoformat(), tx.currency,
                            _money(tx.amount, tx.currency), tx.reference)
        if not keys:
            keys = {_hash("fallback", account, tx.reversal, tx.booked_on.isoformat(), tx.currency,
                          _money(tx.amount, tx.currency), tx.reference, tx.payer, tx.description)
                    for account in self.accounts}
        return keys, fingerprint

    def _original_keys(self, tx):
        return {_hash(account, False, value) for account in self.accounts
                for value in tx.original_ids or tx.identifiers}

    def _previous(self):
        keys, fingerprints = set(), set()
        for tx in self.statement.transactions:
            aliases, fingerprint = self._keys(tx)
            keys.update(aliases)
            fingerprints.add(fingerprint)
            if tx.reversal:
                keys.update(self._original_keys(tx))
        self.fingerprints.update(row[0] for row in scoped(BankPosting).with_entities(
            BankPosting.fingerprint).filter(BankPosting.fingerprint.in_(fingerprints)))
        lookup = scoped(BankIdentifier).with_entities(BankIdentifier.digest, BankIdentifier.posting_id)
        aliases = [row for group in batched(keys, 4000) for row in lookup.filter(BankIdentifier.digest.in_(group))]
        self.identifiers.update(row.digest for row in aliases)
        if not any(tx.reversal for tx in self.statement.transactions):
            return
        postings = scoped(BankPosting).join(Payment, Payment.id == BankPosting.payment_id).filter(
            Payment.organization_id == org_id(), Payment.reverses_id.is_(None),
            BankPosting.id.in_({row.posting_id for row in aliases})
        ).with_entities(BankPosting.id, BankPosting.gross, Payment)
        credits = {pid: Credit(p.invoice_id, p.date, gross, p.amount, p.reference, p, p.reversal is not None)
                   for pid, gross, p in postings}
        for alias, pid in aliases:
            if pid in credits:
                self.credits[alias] = credits[pid]

    def _invoices(self, accounts):
        # Match the reference frozen at issuance, never the invoice number, an
        # unstructured note, the current numbering rules or a customer name.
        refs = {tx.reference for tx in self.statement.transactions if tx.reference}
        value = Invoice.options["payment_reference"]["value"].as_string()
        query = scoped(Invoice).filter_by(kind="invoice", state="issued").filter(or_(
            Invoice.total - Invoice.credited + Invoice.reminder_fees > Invoice.paid + Invoice.fees_paid,
            value.in_(refs), Invoice.id.in_({c.invoice_id for c in self.credits.values()}),
        )).with_entities(
            Invoice.id, Invoice.number, Invoice.currency, Invoice.version, Invoice.issue_date,
            Invoice.customer["name"].as_string().label("customer"),
            Invoice.business["iban"].as_string().label("account"),
            Invoice.options["payment_reference"]["type"].as_string().label("ref_type"),
            value.label("ref_value"),
            (Invoice.total - Invoice.credited + Invoice.reminder_fees).label("due"),
            (Invoice.total - Invoice.credited - Invoice.paid + Invoice.reminder_fees - Invoice.fees_paid).label("balance"),
        ).order_by(Invoice.id.desc())
        self.docs = {}
        for doc in query:
            if doc.account and iban.compact(doc.account) not in accounts:
                continue
            self.docs[doc.id] = doc
            if doc.ref_value and doc.ref_type in ("QRR", "SCOR"):
                self.by_reference[doc.ref_type, doc.ref_value].append(doc.id)

    def _existing_payments(self):
        dates = {t.booked_on for t in self.statement.transactions}
        rows = scoped(Payment).filter(
            Payment.date.in_(dates), Payment.reverses_id.is_(None), ~Payment.reversal.has(),
        ).with_entities(Payment.invoice_id, Payment.date, Payment.amount)
        self.existing = set(rows)

    def _assess(self, index, tx, choice):
        keys, fingerprint = self._keys(tx)
        matches = self.by_reference.get((tx.reference_type, tx.reference), [])
        suggested = matches[0] if len(matches) == 1 else None
        manual = type(choice) is int
        target = choice if manual else suggested
        currency = tx.currency
        status = "ambiguous" if len(matches) > 1 else "unmatched"
        credit = None
        if tx.reversal:
            originals = {id(self.credits[k]): self.credits[k] for k in self._original_keys(tx) if k in self.credits}
            credit = next(iter(originals.values())) if len(originals) == 1 else None
            target = credit.invoice_id if credit else None
        doc = self.docs.get(target)
        before = self.balances.get(target, Decimal(0))
        applied = excess = Decimal(0)
        select = False
        if manual and (tx.reversal or not doc or doc.currency != currency):
            raise ValueError("Invalid assignment")
        if keys & self.identifiers:
            status = "duplicate"
        elif tx.booked_on > self.today:
            status = "future"
        elif choice is False:
            status = "skipped"
        elif tx.reversal:
            if credit and credit.reversed:
                status = "duplicate"
            elif (not doc or not credit or credit.gross != tx.amount or credit.booked_on > tx.booked_on
                  or credit.amount > doc.due - before
                  or doc.currency != currency or (tx.reference and tx.reference != (credit.reference or doc.ref_value))):
                status = "unmatched_reversal"
            else:
                status = "reversal"
                applied = -credit.amount
                select = True
                credit.reversed = True
        elif doc and doc.currency != currency:
            status = "currency_mismatch"
        elif doc and before <= 0:
            status = "paid"
        elif not manual and (fingerprint in self.fingerprints or (target, tx.booked_on, tx.amount) in self.existing):
            status = "possible_duplicate"
        elif doc and not manual and tx.booked_on < doc.issue_date:
            # A previous system may have used the same invoice sequence.
            status = "before_issue"
        elif doc:
            excess = max(Decimal(0), tx.amount - before)
            status = "overpaid" if excess else ("matched" if tx.amount == before else "partial")
            if not excess or manual or choice is True:
                select = True
                applied = tx.amount - excess
                credit = Credit(target, tx.booked_on, tx.amount, applied, tx.reference)
                self.existing.add((target, tx.booked_on, applied))
                for key in keys:
                    self.credits[key] = credit

        if doc:
            self.versions[doc.id] = doc.version
        if select:
            self.selected.append(Selection(index, credit, keys, fingerprint))
            self.identifiers.update(keys)
            self.fingerprints.add(fingerprint)
            self.balances[target] -= applied
        return {
            "index": index, "date": tx.booked_on.isoformat(), "amount": _money(tx.amount, currency),
            "currency": currency, "payer": tx.payer, "description": tx.description,
            "reference": tx.reference, "reversal": tx.reversal, "status": status,
            "invoice_id": doc.id if doc else None, "suggested_id": suggested,
            "number": doc.number if doc else "", "customer": doc.customer if doc else "",
            "balance": _money(max(Decimal(0), before), doc.currency if doc else currency),
            "applied": _money(applied, currency),
            "remaining": _money(max(Decimal(0), before - applied), doc.currency if doc else currency),
            "excess": _money(excess, currency), "selected": select,
        }

    def preview(self):
        account = self.statement.iban
        return {
            "kind": self.statement.kind, "account": account[:2] + " •••• " + account[-4:],
            "currency": self.statement.currency, "skipped": self.statement.skipped, "rows": self.rows,
            "invoices": [{"id": d.id, "number": d.number, "customer": d.customer, "currency": d.currency,
                          "balance": _money(d.balance, d.currency)} for d in self.docs.values() if d.balance > 0],
        }

    def history_rows(self):
        # Discard payer names and free text, including for unmatched credits.
        return [{**row, "payer": "", "description": ""} for row in self.rows]

    def post(self, item):
        ids = {s.credit.invoice_id for s in self.selected}
        # Always lock in the same order. Any intervening payment, fee, correction
        # or cancellation invalidates the entire review, including other rows.
        invoices = scoped(Invoice).filter(Invoice.id.in_(ids)).order_by(Invoice.id).with_for_update()
        locked = {doc.id: doc for doc in invoices}
        if len(locked) != len(ids) or any(d.version != self.versions[d.id] for d in locked.values()):
            abort(409, "Review the changed balances again.")
        db.session.flush()
        for selection in self.selected:
            tx = self.statement.transactions[selection.index]
            credit = selection.credit
            if tx.reversal and not credit.payment.id:
                db.session.flush()
            payment = register_payment(locked[credit.invoice_id], {
                "amount": _money(credit.amount, tx.currency), "currency": tx.currency,
                "date": tx.booked_on.isoformat(), "reference": tx.reference,
            }, reversal_of=credit.payment if tx.reversal else None)
            if not tx.reversal:
                credit.payment = payment
            selection.payment = payment
        db.session.flush()
        postings = [BankPosting(organization_id=item.organization_id, import_id=item.id, payment_id=s.payment.id,
                                gross=self.statement.transactions[s.index].amount, fingerprint=s.fingerprint)
                    for s in self.selected]
        db.session.add_all(postings)
        db.session.flush()
        db.session.add_all(BankIdentifier(organization_id=item.organization_id, posting_id=p.id, digest=key)
                           for s, p in zip(self.selected, postings) for key in s.keys)
