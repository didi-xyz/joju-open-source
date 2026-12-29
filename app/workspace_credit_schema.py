"""Workspace contract for invoice credits and external refunds."""
from .workspace_contract import (
    CURRENCY, DAY, DAY_1, ID, MONEY, PDF, TEXT, VERSION, array, body, download, enum, params,
    result, row, success, text,
)


def schemas():
    vat = row(name=TEXT, rate=TEXT, amount=MONEY)
    amounts = dict(amount=MONEY, tax=MONEY, net=MONEY, taxes=array(vat))
    common = dict(invoice_id=ID, invoice_number=TEXT, version=VERSION, date=DAY, currency=CURRENCY,
                  refundable=MONEY)
    note = dict(**common, **amounts, number=TEXT, reason=TEXT, balance=MONEY,
                lines=array(row(position=ID, name=TEXT, **amounts)))
    return {
        "CreditPreview": row(**note),
        "CreditNote": row(id=ID, **note),
        "Refund": row(id=ID, **common, method=TEXT, reference=TEXT, amount=MONEY),
        "CreditLedger": row(invoice_id=ID, number=TEXT, version=VERSION, currency=CURRENCY,
                            credited=MONEY, refunded=MONEY, balance=MONEY, refundable=MONEY,
                            available=array(row(position=ID, name=TEXT, amount=MONEY)),
                            credit_notes=array("CreditNote"), refunds=array("Refund")),
    }


def describe(op, endpoint, method, path):
    action = endpoint.split(".")[1]
    op["tags"] = ["credit-notes"]
    common = dict(invoice_id=1, invoice_number="0001", date=DAY_1, currency="CHF")
    amounts = dict(amount="10.81", tax="0.81", net="10.00",
                   taxes=[dict(name="VAT", rate="8.1", amount="0.81")])
    example = dict(**common, **amounts, number="CN-0001-01", reason="Returned item", balance="0.00",
                   refundable="10.81", lines=[dict(position=1, name="Cable", **amounts)])
    refund = dict(method="Bank transfer", reference="BANK-472", amount="10.81")
    issued = dict(example, id=1, version=5)
    recorded = dict(**common, **refund, id=1, version=6, refundable="0.00")
    if action == "listing":
        result(op, "List credits, refunds and remaining amounts",
               "Issued invoices outside trash. Available positions are one-based, including shipping last. "
               "Amounts include tax and discounts. Each entry stores the resulting balance or refund due at that time. "
               "The top-level fields are current. Credited invoices keep their original payment references.",
               "CreditLedger", dict(invoice_id=1, number="0001", version=6, currency="CHF", credited="10.81",
                                    refunded="10.81", refundable="0.00", balance="0.00",
                                    available=[dict(position=1, name="Cable", amount="10.81")],
                                    credit_notes=[issued], refunds=[recorded]))
        return
    if action == "pdf":
        params(op, inline=enum("1"))
        download(op, "Download a credit note PDF",
                 "Use the credit note id from issue or listing. Set inline=1 to preview the PDF.", PDF)
        return

    retry = (" Repeat the identical request and Idempotency-Key for a 200 replay of the original response. "
             "The key is scoped to this API key, invoice and operation. A changed body returns 409.")
    if action != "preview":
        op["parameters"].append(dict(name="Idempotency-Key", required=False, example="return-17",
                                     schema={**TEXT, "pattern": "^[A-Za-z0-9_.:-]{1,128}$"}, **{"in": "header"}))
    day = {**DAY, "description": "Defaults to today in Switzerland. No future dates."}
    positive = {**MONEY, "pattern": r"^(?!0+(?:\.0+)?$)[0-9]{1,15}(\.[0-9]{1,3})?$"}
    if action == "refund":
        body(op, dict(version=VERSION, date=day, method=text(80, True), reference=text(240, True), amount=positive),
             dict(version=5, **refund), ("version", "method", "reference", "amount"))
        result(op, "Record a completed customer refund",
               "Records an external payout in the invoice currency. Joju does not transfer funds. "
               "Use at most the current refundable amount. The date must be on or after all related credits, "
               "payments and refunds. Reduces net cash only. Original payment records are preserved." + retry,
               "Refund", recorded, 201)
        op["responses"]["200"] = success("Existing refund", "Refund", recorded)
        return
    line = {**row(position=ID, amount=positive), "additionalProperties": False}
    body(op, dict(version=VERSION, reason=text(500, True), date=day, lines=array(line, minItems=1, maxItems=1001)),
         dict(version=4, reason="Returned item", lines=[dict(position=1, amount="10.81")]), ("version", "reason"))
    rules = ("Issued invoices outside trash, without an outstanding correction. Omit lines for the full remaining "
             "invoice including shipping, excluding reminder fees. For partial credits, use each available position "
             "once and specify a gross amount in the invoice currency up to its remaining value. Tax is allocated "
             "from the original rounded amounts. Date cannot precede the invoice or an earlier credit.")
    if action == "preview":
        result(op, "Preview a full or partial credit", rules + " No records are changed. "
               "The number is provisional. Submit the same request to issue.", "CreditPreview", dict(example, version=4))
    else:
        result(op, "Issue a full or partial credit note", rules + " Creates an immutable credit and reduces "
               "the invoice balance. A paid excess becomes refundable. No money moves automatically." + retry,
               "CreditNote", issued, 201)
        op["responses"]["200"] = success("Existing credit note", "CreditNote", issued)
