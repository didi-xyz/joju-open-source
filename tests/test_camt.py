"""Synthetic bank statements, with no customer data or live bank connections."""

from datetime import date
from decimal import Decimal
from pathlib import Path
import re

import pytest

from app import camt
from app.payment_reference import payment_reference


IBAN = "CH9300762011623852957"
QR_IBAN = "CH4431999123000889012"
QRR = "210000000003139471430009017"
SCOR = "RF18539007547034"


def test_public_camt_example_matches_joju_invoice_number_and_account():
    sample = Path(__file__).resolve().parents[1] / "app/static/api/camt-example.xml"
    statement = camt.parse_camt(sample.read_bytes())
    assert statement.kind == "camt.054.001.08" and statement.iban == IBAN
    row, = statement.transactions
    assert row.reference_type == "SCOR" and row.reference == payment_reference("0001", IBAN)["value"]
    assert row.currency == "CHF" and row.amount == 100 and row.booked_on == date(2026, 1, 13)
    assert row.identifiers == ("bank:JOJU-DEMO-PAYMENT-01",)


def report(entries, *, account=IBAN, currency="CHF", tag="Stmt"):
    ccy = f"<Ccy>{currency}</Ccy>" if currency else ""
    return f"<{tag}><Acct><Id><IBAN>{account}</IBAN></Id>{ccy}</Acct>{entries}</{tag}>"


def xml(entries, kind="053", version="08", reports=None, prefix=""):
    wrapper, tag = ("BkToCstmrStmt", "Stmt") if kind == "053" else ("BkToCstmrDbtCdtNtfctn", "Ntfctn")
    data = reports if reports is not None else report(entries, tag=tag)
    text = f"<Document><{wrapper}><GrpHdr><MsgId>bank-report</MsgId></GrpHdr>{data}</{wrapper}></Document>"
    if prefix:
        text = re.sub(r"<(/?)", rf"<\1{prefix}:", text)
    namespace = f"urn:iso:std:iso:20022:tech:xsd:camt.{kind}.001.{version}"
    declaration = "xmlns:" + prefix if prefix else "xmlns"
    return text.replace("Document>", f'Document {declaration}="{namespace}">', 1).encode()


def entry(details="", *, amount="100.00", flag="", direction="CRDT", status="<Cd>BOOK</Cd>",
          booking="<BookgDt><Dt>2026-01-02</Dt></BookgDt>", bank="booking-1", extra=""):
    return (f'<Ntry><Amt Ccy="CHF">{amount}</Amt><CdtDbtInd>{direction}</CdtDbtInd>{flag}'
            f'<Sts>{status}</Sts>{booking}<AcctSvcrRef>{bank}</AcctSvcrRef>{extra}'
            f'<NtryDtls>{details}</NtryDtls></Ntry>')


def structured(value, code="<Cd>SCOR</Cd>"):
    kind = f"<Tp><CdOrPrtry>{code}</CdOrPrtry></Tp>" if code else ""
    return f"<Strd><CdtrRefInf>{kind}<Ref>{value}</Ref></CdtrRefInf></Strd>"


def tx(reference="", *, fields="", refs="", amount=""):
    return (f"<TxDtls><Refs>{refs}</Refs>{amount}{fields}"
            f"<RmtInf>{reference}</RmtInf></TxDtls>")


@pytest.mark.parametrize("kind, version, prefix, status", [
    ("053", "04", "", "BOOK"), ("054", "04", "camt", "BOOK"),
    ("053", "08", "iso", "<Cd>BOOK</Cd>"), ("054", "08", "", "<Cd>BOOK</Cd>"),
    ("053", "02", "", "BOOK"), ("054", "11", "x", "<Cd>BOOK</Cd>"),
])
def test_legacy_and_current_reports(kind, version, prefix, status):
    name = "<Nm>Alp &amp; Co.</Nm>"
    if version >= "08":
        name = f"<Pty>{name}</Pty>"
    fields = f"<RltdPties><Dbtr>{name}</Dbtr></RltdPties>"
    item = tx(structured("rf18 5390 0754 7034"), fields=fields, refs="<AcctSvcrRef>D-9</AcctSvcrRef>")
    data = xml(entry(item, status=status), kind, version, prefix=prefix)
    statement = camt.parse_camt(data)
    assert statement.iban == IBAN and statement.currency == "CHF"
    assert statement.kind == f"camt.{kind}.001.{version}"
    row, = statement.transactions
    assert row.amount == Decimal("100.00") and row.currency == "CHF"
    assert row.booked_on == date(2026, 1, 2)
    assert row.payer == "Alp & Co." and row.description == "D-9"
    assert row.identifiers == ("bank:D-9", "bank:booking-1")
    assert row.reference == SCOR and row.reference_type == "SCOR" and not row.reversal


def test_only_booked_credits_and_explicit_reversals_of_credits():
    entries = [entry(status=value) for value in ("PDNG", "<Cd>INFO</Cd>", "<Prtry>BOOK</Prtry>")]
    entries.extend([entry(direction="DBIT"), entry(flag="<RvslInd>true</RvslInd>"),
                    entry(tx(structured(SCOR)), bank="credit"),
                    entry(tx(structured(SCOR), refs="<OrgnlAcctSvcrRef>credit</OrgnlAcctSvcrRef>"),
                          direction="DBIT", flag="<RvslInd>1</RvslInd>", bank="debit")])
    statement = camt.parse_camt(xml("".join(entries)))
    assert statement.skipped == 5
    credit, reversal = statement.transactions
    assert reversal.reversal and not credit.reversal
    assert reversal.original_ids == credit.identifiers == ("bank:credit",)
    assert reversal.identifiers == ("bank:debit",)
    assert reversal.amount == credit.amount == 100


def test_parse_batches_without_inheriting_shared_identifiers():
    first = tx(structured("21 00000 00003 13947 14300 09017", "<Prtry>QRR</Prtry>"),
               refs="<AcctSvcrRef>booking-1</AcctSvcrRef><TxId>TX-1</TxId>",
               amount='<Amt Ccy="CHF">2.05</Amt><CdtDbtInd>CRDT</CdtDbtInd>')
    second = tx(structured(QRR, "<Cd>QRR</Cd>"),
                refs="<AcctSvcrRef>D-2</AcctSvcrRef><EndToEndId>not-a-bank-id</EndToEndId>",
                amount='<AmtDtls><TxAmt><Amt Ccy="CHF">97.95</Amt></TxAmt></AmtDtls>')
    details = "<Btch><NbOfTxs>2</NbOfTxs></Btch>" + first + second
    body = entry(details, extra=f"<NtryRef>{QR_IBAN}/210000</NtryRef>")
    a, b = camt.parse_camt(xml(body)).transactions
    assert a.amount == Decimal("2.05") and b.amount == Decimal("97.95")
    assert a.creditor_iban == b.creditor_iban == QR_IBAN
    assert a.reference == b.reference == QRR and a.reference_type == b.reference_type == "QRR"
    assert a.identifiers == ("tx:TX-1",) and b.identifiers == ("bank:D-2",)
    repeated_groups = entry(first + "</NtryDtls><NtryDtls>" + second,
                            extra=f"<NtryRef>{QR_IBAN}</NtryRef>")
    assert camt.parse_camt(xml(repeated_groups, "054")).transactions == [a, b]


@pytest.mark.parametrize("entry_ref, creditor", [(QR_IBAN, IBAN), (IBAN, QR_IBAN), (QR_IBAN, QR_IBAN)])
def test_qr_iban_kept_separate_from_actual_statement_account(entry_ref, creditor):
    fields = f"<RltdPties><CdtrAcct><Id><IBAN>{creditor}</IBAN></Id></CdtrAcct></RltdPties>"
    detail = tx(structured(QRR, "<Prtry>QRR</Prtry>"), fields=fields)
    data = xml(entry(detail, extra=f"<NtryRef>{entry_ref}/210000</NtryRef>"))
    statement = camt.parse_camt(data)
    assert statement.iban == IBAN and statement.transactions[0].creditor_iban == QR_IBAN
    with pytest.raises(camt.CamtError, match="account"):
        camt.parse_camt(data.replace(b"<CdtrAcct><Id><IBAN>" + creditor.encode(),
                                     b"<CdtrAcct><Id><IBAN>CH5800791123000889012"))


def test_external_breakdowns_are_never_an_extra_payment():
    external = entry(extra="<AddtlInfInd><MsgNmId>camt.054.001.08</MsgNmId></AddtlInfInd>")
    summary = entry("<Btch><NbOfTxs>3</NbOfTxs></Btch>")
    statement = camt.parse_camt(xml(external + summary + entry(bank="cash")))
    assert statement.skipped == 2
    item, = statement.transactions
    assert item.identifiers == ("bank:cash",) and not item.reference


def test_only_transaction_level_remittance_can_trigger_matching():
    body = entry(extra=f"<RmtInf>{structured(SCOR)}</RmtInf>")
    row, = camt.parse_camt(xml(body)).transactions
    assert row.reference == "" and row.identifiers == ("bank:booking-1",)


@pytest.mark.parametrize("information", [
    structured("RF17539007547034"), structured(SCOR, "<Prtry>QRR</Prtry>"),
    structured(QRR, "<Cd>SCOR</Cd>"), structured(QRR[:-1] + "0", "<Prtry>QRR</Prtry>"),
    structured("0" * 27, "<Prtry>QRR</Prtry>"), structured(SCOR) + structured("RF97INV0042"),
    f"<Ustrd>{SCOR}</Ustrd>", structured(SCOR, "<Cd>OTHER</Cd>"),
])
def test_ambiguous_unstructured_and_invalid_references_require_manual_review(information):
    row, = camt.parse_camt(xml(entry(tx(information)))).transactions
    assert row.reference == row.reference_type == ""


def test_manual_review_hints_are_bounded_and_do_not_promote_placeholder_ids():
    fields = "<RltdPties><Dbtr><Nm>Alp\nStudio\u202e</Nm></Dbtr></RltdPties>"
    refs = "<TxId>NOTPROVIDED</TxId><EndToEndId>123</EndToEndId>"
    item = tx("<Ustrd>" + "x" * 300 + "</Ustrd>", fields=fields, refs=refs)
    row, = camt.parse_camt(xml(entry(item, bank="NONREF"))).transactions
    assert row.description == "x" * 150 and row.payer == "Alp Studio" and not row.identifiers


def test_account_and_dates_are_validated_per_statement_and_notification():
    booking = "<BookgDt><DtTm>2026-03-31T23:59:59-02:00</DtTm></BookgDt>"
    reports = report(entry(booking=booking), currency="") + report(entry(), account="ch93 0076 2011 6238 5295 7")
    first, second = camt.parse_camt(xml("", reports=reports)).transactions
    assert first.booked_on == date(2026, 3, 31) and second.booked_on == date(2026, 1, 2)
    credit = entry(booking="<ValDt><Dt>2026-04-04</Dt></ValDt>")
    assert camt.parse_camt(xml(credit, "054")).transactions[0].booked_on == date(2026, 4, 4)
    assert camt.parse_camt(xml("", reports=report("", account=QR_IBAN))).iban == QR_IBAN


@pytest.mark.parametrize("data, code", [
    (xml("", reports=report(entry()) + report(entry(), account=QR_IBAN)), "account"),
    (xml("", reports=report(entry(), account="CH1000762011623852957")), "account"),
    (xml("", reports=report(entry(), currency="EUR")), "currency"),
    (xml("", reports=report(entry(), currency="XXX")), "currency"),
    (xml(entry(tx(amount='<Amt Ccy="EUR">100</Amt>'))), "currency"),
    (xml(entry(tx() + tx())), "batch"),
    (xml(entry(tx(amount='<Amt Ccy="CHF">20</Amt>') * 2)), "batch"),
    (xml(entry("<Btch><NbOfTxs>3</NbOfTxs></Btch>" + tx())), "batch"),
    (xml(entry('<Btch><TtlAmt Ccy="CHF">99.00</TtlAmt></Btch>' + tx())), "batch"),
    (xml(entry(tx(fields="<CdtDbtInd>DBIT</CdtDbtInd>"))), "batch"),
    (xml(entry(booking="<BookgDt><Dt>2025-02-29</Dt></BookgDt>")), "date"),
    (xml(entry(booking="")), "date"),
    (xml(entry(flag="<RvslInd>unknown</RvslInd>")), "invalid_entry"),
    (xml(entry(status="<Cd>BOOK</Cd><Cd>PDNG</Cd>")), "invalid_entry"),
    (xml(entry(extra='<Amt Ccy="CHF">1</Amt>')), "invalid_entry"),
])
def test_invalid_entries_cannot_create_partially_importable_reports(data, code):
    with pytest.raises(camt.CamtError) as error:
        camt.parse_camt(data)
    assert error.value.code == code


@pytest.mark.parametrize("amount", ["1.005", "0", "-1", "9999999999999999", "1e3", "NaN", "Inf"])
def test_amounts_are_exact_positive_minor_units(amount):
    with pytest.raises(camt.CamtError, match="amount"):
        camt.parse_camt(xml(entry(amount=amount)))


@pytest.mark.parametrize("data", [
    b"", b"<Document>", b"<Document/>", b"not XML", xml("").replace(b".053.", b".052."),
    xml("").replace(b".053.", b".054."), xml("").replace(b"urn:iso:", b"urn:vendor:"),
    xml(entry()).replace(b"<Sts>", b'<Sts xmlns="urn:other">'),
    b"<!DOCTYPE Document>" + xml(entry()),
    b'<!DOCTYPE Document [<!ENTITY x "credit">]>' + xml(entry(bank="&x;")),
    b'<!DOCTYPE Document SYSTEM "https://example.invalid/bank.dtd">' + xml(entry()),
    xml(entry(extra='<xi:include xmlns:xi="http://www.w3.org/2001/XInclude" href="file:///missing"/>')),
    xml("<x>" * 50 + "</x>" * 50), xml("<x/>" * 120_001), b"x" * (camt.MAX_BYTES + 1),
], ids=lambda data: str(len(data)))
def test_xml_validation_fails_closed(data):
    with pytest.raises(camt.CamtError) as error:
        camt.parse_camt(data)
    assert error.value.code in {"unsupported", "invalid_xml", "too_large"}


def test_transaction_limit_applies_across_periods(monkeypatch):
    monkeypatch.setattr(camt, "MAX_TRANSACTIONS", 1)
    with pytest.raises(camt.CamtError, match="too_large"):
        camt.parse_camt(xml("", reports=report(entry()) * 2))
