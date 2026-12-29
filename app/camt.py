"""Read booked incoming payments from Swiss ISO 20022 bank reports.

SIX IG Cash Management SPS 2026, sections 3.3, 3.8, 3.9, 4.1 and 4.3.
https://www.six-group.com/dam/download/banking-services/standardization/sps/ig-cash-management-sps-2026-en.pdf

The parser returns only the fields needed for reconciliation. It never resolves
external schemas, persists bank files or makes decisions about invoice ownership.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import re
from xml.etree.ElementTree import Element, TreeBuilder

from defusedxml.ElementTree import DefusedXMLParser, ParseError
from stdnum import iban, iso11649
from stdnum.ch import esr

from .finance import PRECISIONS, money


MAX_BYTES = 5 * 1024 * 1024
MAX_TRANSACTIONS = 2000
_DOCUMENT = re.compile(
    r"\{urn:iso:std:iso:20022:tech:xsd:(camt\.(053|054)\.001\.(?:0[1-9]|1[0-4]))\}Document"
)


class CamtError(ValueError):
    """Stable error codes avoid disclosing XML contents in responses or logs."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Transaction:
    amount: Decimal
    currency: str
    booked_on: date
    reference: str
    reference_type: str
    payer: str
    description: str
    reversal: bool
    identifiers: tuple[str, ...]
    original_ids: tuple[str, ...]
    creditor_iban: str


@dataclass(frozen=True)
class Statement:
    kind: str
    iban: str
    currency: str
    transactions: list[Transaction]
    skipped: int


class _ReportBuilder(TreeBuilder):
    """Bound memory and validate the namespace before using local tag names."""

    depth = nodes = 0
    namespace = ""

    def start_ns(self, prefix, uri):
        if len(uri or "") > 256 or len(prefix or "") > 80:
            raise CamtError("too_large")

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        if self.depth > 32 or self.nodes > 120_000 or len(attrs) > 16 or len(tag) > 160:
            raise CamtError("too_large")
        if self.depth == 1:
            match = _DOCUMENT.fullmatch(tag)
            if not match:
                raise CamtError("unsupported")
            self.kind, self.message = match.groups()
            self.namespace = tag.removesuffix("Document")
        if not tag.startswith(self.namespace):
            raise CamtError("unsupported")
        return super().start(tag[len(self.namespace):], attrs)

    def end(self, tag):
        self.depth -= 1
        node = super().end(tag[len(self.namespace):])
        if len(node.text or "") > 16_384:
            raise CamtError("too_large")
        return node


def _one(node, path):
    """Never silently use the first of two conflicting values."""
    for name in path.split("/"):
        if node is None:
            return None
        children = node.findall(name)
        if len(children) > 1:
            raise CamtError("invalid_entry")
        node = children[0] if children else None
    return node


def _text(node, path):
    value = _one(node, path)
    if value is None:
        return ""
    if len(value):
        raise CamtError("invalid_entry")
    return (value.text or "").strip()


def _display(value):
    return "".join(c for c in " ".join(value.split()) if c.isprintable())[:150]


def _iban(raw):
    value = "".join(raw.split())
    if not re.fullmatch(r"[A-Za-z0-9]{15,34}", value) or not iban.is_valid(value):
        raise CamtError("account")
    return value.upper()


def _booked(entry):
    status = _one(entry, "Sts")
    if status is None:
        raise CamtError("invalid_entry")
    if len(status):
        if len(status) != 1 or (status.text or "").strip():
            raise CamtError("invalid_entry")
        return _text(status, "Cd") == "BOOK"
    return (status.text or "").strip() == "BOOK"


def _date(entry, notification):
    value = _one(entry, "BookgDt")
    # camt.054 may supply only a value date. Never invent a date from the
    # file creation timestamp or today's date.
    if notification and value is None:
        value = _one(entry, "ValDt")
    if value is None or len(value) != 1:
        raise CamtError("date")
    day, timestamp = _text(value, "Dt"), _text(value, "DtTm")
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
            return date.fromisoformat(day)
        if re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T", timestamp):
            return datetime.fromisoformat(timestamp).date()
    except ValueError:
        pass
    raise CamtError("date")


def _amount(element, currency):
    if element is None or len(element):
        raise CamtError("amount")
    if currency not in PRECISIONS or element.get("Ccy") != currency:
        raise CamtError("currency")
    try:
        amount = money((element.text or "").strip(), currency)
    except ValueError:
        raise CamtError("amount") from None
    if amount <= 0:
        raise CamtError("amount")
    return amount


def _reference(detail):
    # Only a single structured creditor reference is safe to auto-match.
    # Retain invalid values as display hints, never as candidate payment IDs.
    refs = detail.findall("RmtInf/Strd/CdtrRefInf")
    if len(refs) != 1:
        return "", "", ""
    info = refs[0]
    raw = _text(info, "Ref")
    value = "".join(raw.split())
    code = _text(info, "Tp/CdOrPrtry/Cd")
    proprietary = _text(info, "Tp/CdOrPrtry/Prtry")
    kind = code or proprietary
    if not (code and proprietary) and value.isascii():
        value = value.upper()
        if kind in ("", "QRR") and re.fullmatch(r"[0-9]{27}", value) and value.strip("0") and esr.is_valid(value):
            return "QRR", value, ""
        if (kind in ("", "SCOR") and re.fullmatch(r"RF[0-9]{2}[A-Z0-9]{1,21}", value)
                and _text(info, "Tp/Issr") in ("", "ISO") and iso11649.is_valid(value)):
            return "SCOR", value, ""
    return "", "", raw


def _bank_ids(detail, entry_ref, batch, reversal):
    # NtryRef may be an IBAN shared by many bookings. EndToEndId is chosen
    # by the sender. Neither is an individual bank transaction identifier.
    identifiers, original = [], []
    refs = _one(detail, "Refs")

    def add(target, prefix, value):
        if not value or value.upper().replace(" ", "") in ("NOTPROVIDED", "NONREF", "NOTAVAILABLE", "N/A"):
            return
        if len(value) > 105 or not value.isprintable():
            raise CamtError("invalid_entry")
        if value.strip("0-"):
            target.append(prefix + ":" + (value.lower() if prefix == "uetr" else value))

    for tag, prefix in (("AcctSvcrRef", "bank"), ("TxId", "tx"), ("UETR", "uetr"), ("AcctSvcrTxId", "bank-tx")):
        value = _text(refs, tag)
        if not (batch and tag == "AcctSvcrRef" and value == entry_ref):
            add(identifiers, prefix, value)
        if reversal:
            for source in (refs, _one(detail, "RtrInf")):
                add(original, prefix, _text(source, "Orgnl" + tag))
    if not batch:
        add(identifiers, "bank", entry_ref)
    return tuple(dict.fromkeys(identifiers)), tuple(dict.fromkeys(original))


def _creditor_account(detail, payment_account, statement_account):
    raw = _text(detail, "RltdPties/CdtrAcct/Id/IBAN")
    if not raw:
        return payment_account
    creditor = _iban(raw)
    if not payment_account or creditor == payment_account:
        return creditor
    # SIX pp. 47, 63 and 90. The QR-IBAN in NtryRef can accompany the
    # ordinary account in CdtrAcct. Keep the QR-IBAN for the workspace check.
    accounts = {creditor, payment_account}
    if statement_account in accounts and not re.match(r"(CH|LI)[0-9]{2}3[01][0-9]{3}", statement_account):
        other = (accounts - {statement_account}).pop()
        if re.match(r"(CH|LI)[0-9]{2}3[01][0-9]{3}", other):
            return other
    raise CamtError("account")


def _transactions(entry, notification, account, currency):
    if not _booked(entry):
        return []
    direction = _text(entry, "CdtDbtInd")
    flag = _text(entry, "RvslInd")
    if direction not in ("CRDT", "DBIT") or flag not in ("", "false", "0", "true", "1"):
        raise CamtError("invalid_entry")
    reversal = flag in ("true", "1")
    if (direction == "DBIT") != reversal:
        return []

    # A total pointing to an external .054 breakdown is not another credit.
    groups = entry.findall("NtryDtls")
    details = entry.findall("NtryDtls/TxDtls")
    if len(details) > MAX_TRANSACTIONS:
        raise CamtError("too_large")
    if not details and (entry.find("AddtlInfInd") is not None or entry.find("NtryDtls/Btch") is not None):
        return []
    when = _date(entry, notification)
    element = _one(entry, "Amt")
    if element is None:
        raise CamtError("amount")
    currency = currency or element.get("Ccy")
    total = _amount(element, currency)
    batch_totals = []
    for group in groups:
        size = len(group.findall("TxDtls"))
        count = _text(group, "Btch/NbOfTxs")
        if count and (not re.fullmatch(r"[0-9]{1,15}", count) or int(count) != size):
            raise CamtError("batch")
        if _text(group, "Btch/CdtDbtInd") not in ("", direction):
            raise CamtError("batch")
        declared = _one(group, "Btch/TtlAmt")
        batch_totals.append((size, _amount(declared, currency) if declared is not None else None))
    batch = len(details) > 1
    booking_id = _text(entry, "AcctSvcrRef")
    note = _text(entry, "AddtlNtryInf")
    payment_account = _text(entry, "NtryRef").split("/", 1)[0].upper()
    if not re.fullmatch(r"(CH|LI)[A-Z0-9]{19}", payment_account):
        payment_account = ""
    else:
        payment_account = _iban(payment_account)

    rows = []
    # If there is no D-level data, the booking can only be matched manually.
    for detail in details or [Element("TxDtls")]:
        if _text(detail, "CdtDbtInd") not in ("", direction):
            raise CamtError("batch")
        direct = _one(detail, "Amt")
        nested = _one(detail, "AmtDtls/TxAmt/Amt")
        if direct is None and nested is None and batch:
            raise CamtError("batch")
        amount = _amount(direct, currency) if direct is not None else total
        if nested is not None:
            legacy_amount = _amount(nested, currency)
            if direct is not None and amount != legacy_amount:
                raise CamtError("amount")
            amount = legacy_amount
        creditor = _creditor_account(detail, payment_account, account)
        ids, original = _bank_ids(detail, booking_id, batch, reversal)
        kind, reference, hint = _reference(detail)
        payer = _text(detail, "RltdPties/Dbtr/Pty/Nm") or _text(detail, "RltdPties/Dbtr/Nm")
        description = (hint or detail.findtext("RmtInf/Ustrd") or detail.findtext("RmtInf/Strd/AddtlRmtInf")
                       or _text(detail, "AddtlTxInf") or note
                       or (ids[0].split(":", 1)[1] if ids else ""))
        rows.append(Transaction(amount, currency, when, reference, kind, _display(payer), _display(description),
                                reversal, ids, original, creditor))
    if sum(row.amount for row in rows) != total:
        raise CamtError("batch" if batch else "amount")
    offset = 0
    for size, declared in batch_totals:
        if declared is not None and sum(row.amount for row in rows[offset:offset + size]) != declared:
            raise CamtError("batch")
        offset += size
    return rows


def parse_camt(data: bytes) -> Statement:
    """Read one .053/.054 file. A file may report several periods for the same account."""
    if not isinstance(data, bytes) or not data:
        raise CamtError("invalid_xml")
    if len(data) > MAX_BYTES:
        raise CamtError("too_large")
    builder = _ReportBuilder()
    parser = DefusedXMLParser(target=builder, encoding="utf-8", forbid_dtd=True,
                              forbid_entities=True, forbid_external=True)
    try:
        parser.feed(data)
        document = parser.close()
    except CamtError:
        raise
    except (ParseError, ValueError, LookupError):
        raise CamtError("invalid_xml") from None

    notification = builder.message == "054"
    wrapper, section = ("BkToCstmrDbtCdtNtfctn", "Ntfctn") if notification else ("BkToCstmrStmt", "Stmt")
    if len(document) != 1 or document[0].tag != wrapper or document[0].find(section) is None:
        raise CamtError("unsupported")
    account = currency = ""
    rows = []
    skipped = 0
    for report in document[0].findall(section):
        identifier = _one(report, "Acct/Id")
        if identifier is None or len(identifier) != 1:
            raise CamtError("account")
        current = _iban(_text(identifier, "IBAN"))
        if account and current != account:
            raise CamtError("account")
        account = current
        code = _text(report, "Acct/Ccy")
        if code and (code not in PRECISIONS or (currency and code != currency)):
            raise CamtError("currency")
        currency = code or currency
        for entry in report.findall("Ntry"):
            part = _transactions(entry, notification, account, currency)
            if part:
                rows.extend(part)
                currency = part[0].currency
            else:
                skipped += 1
            if len(rows) > MAX_TRANSACTIONS:
                raise CamtError("too_large")
    return Statement(builder.kind, account, currency, rows, skipped)
