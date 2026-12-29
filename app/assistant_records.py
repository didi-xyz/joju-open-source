"""Small, explicitly granted record projections for external automation clients."""

from flask import abort, request
from sqlalchemy import or_

from .access import org_id, scoped
from .expenses import Expense
from .finance import PRECISIONS, number
from .i18n import business_today
from .integrations import require_permission
from .models import Customer, Invoice, Payment, Product, Receipt
from .projects import Project, TimeEntry
from .services import as_utc, attach_quote_links, catalog_record, default_taxes, summary
from .validation import choice, integer, iso_date, text


RESOURCES = {
    "customers": Customer,
    "products": Product,
    "projects": Project,
    "time": TimeEntry,
    "receipts": Receipt,
    "expenses": Expense,
    "invoices": Invoice,
    "quotes": Invoice,
    "payments": Payment,
}
DATES = {
    Invoice: Invoice.issue_date,
    Payment: Payment.date,
    Receipt: Receipt.day,
    TimeEntry: TimeEntry.day,
    Expense: Expense.start_date,
}
SEARCH = {
    Customer: (Customer.name, Customer.email),
    Product: (Product.name,),
    Project: (Project.name, Project.customer),
    Invoice: (Invoice.number, Invoice.customer["name"].as_string()),
    Expense: (Expense.label, Expense.supplier),
    Receipt: (Receipt.merchant,),
    TimeEntry: (TimeEntry.description,),
}
STATES = ("draft", "issued", "cancelled", "paid", "overdue", "outstanding", "partial")
EXTRA = {
    Receipt: ("merchant", "period", "day", "amount", "vat", "currency", "category"),
    Project: ("name", "customer", "status", "budget_minutes"),
    TimeEntry: ("day", "project_id", "description", "billable", "seconds"),
    Expense: (
        "label",
        "supplier",
        "amount",
        "vat",
        "currency",
        "start_date",
        "end_date",
        "frequency",
        "category",
    ),
}


def _state(query, resource, state):
    if state in ("draft", "issued", "cancelled"):
        return query.filter(Invoice.state == state)
    if resource != "invoices":
        raise ValueError("Use draft, issued or cancelled for quotes.")
    choice(state, STATES, "status")
    query = query.filter(Invoice.state == "issued")
    due = Invoice.total - Invoice.credited + Invoice.reminder_fees
    received = Invoice.paid + Invoice.fees_paid
    if state == "paid":
        return query.filter(due <= received)
    query = query.filter(due > received)
    if state == "overdue":
        return query.filter(Invoice.due_date < business_today())
    if state == "partial":
        return query.filter(received > 0)
    return query


def _project(row, taxes):
    if isinstance(row, Invoice):
        doc = summary(row, compact=True)
        doc.pop("payment_reference", None)
        doc["reference"] = row.options.get("reference", "")
        return doc
    if isinstance(row, (Customer, Product)):
        return catalog_record(row, company_taxes=taxes)
    if isinstance(row, Payment):
        return {
            "id": row.id,
            "invoice_id": row.invoice_id,
            "number": row.invoice.number,
            "amount": number(row.amount),
            "currency": row.invoice.currency,
            "date": row.date.isoformat(),
            "reverses_id": row.reverses_id,
            "recorded_at": as_utc(row.created_at),
        }
    result = {"id": row.id}
    for field in EXTRA[type(row)]:
        value = getattr(row, field)
        if value is not None:
            if field in {"amount", "vat"}:
                value = number(value)
            elif field in {"day", "start_date", "end_date"}:
                value = value.isoformat()
        result[field] = value
    if isinstance(row, TimeEntry):
        result["billed"] = row.invoice_id is not None
    return result


def records(key, resource, args=None):
    model = RESOURCES.get(resource)
    if not model:
        abort(404)
    require_permission(key, "projects" if resource == "time" else resource)
    query = scoped(model)
    if args is None:
        args = request.args
    allowed = {"after", "limit", "id"}
    if model in (Customer, Product, Receipt):
        query = query.filter_by(archived=False)
    if model is Expense:
        query = query.filter_by(voided=False)
    if model is TimeEntry:
        query = query.join(Project, Project.id == TimeEntry.project_id).filter(
            Project.organization_id == org_id()
        )
        allowed.update(("project_id", "unbilled"))
        if "project_id" in args:
            query = query.filter(TimeEntry.project_id == integer(args["project_id"], "project", 1))
        if "unbilled" in args:
            choice(args["unbilled"], ("true", "false"), "unbilled")
            if args["unbilled"] == "true":
                query = query.filter(
                    TimeEntry.billable.is_(True),
                    TimeEntry.seconds.is_not(None),
                    TimeEntry.invoice_id.is_(None),
                )
    if model is Payment:
        from sqlalchemy.orm import contains_eager

        query = (
            query.join(Payment.invoice)
            .options(contains_eager(Payment.invoice))
            .filter(Invoice.organization_id == org_id(), Invoice.kind == "invoice")
        )
    if model is Invoice:
        allowed.update(("status", "filing"))
        query = query.filter_by(kind=resource[:-1])
        filing = choice(args.get("filing", "active"), ("active", "archived", "all"), "filing")
        query = query.filter(Invoice.filing != "trash" if filing == "all" else Invoice.filing == filing)
        if "status" in args:
            query = _state(query, resource, args["status"])
    if model in DATES:
        allowed.update(("start", "end"))
        for field in ("start", "end"):
            if field in args:
                day = iso_date(args[field], field)
                column = DATES[model]
                query = query.filter(column >= day if field == "start" else column <= day)
        if "start" in args and "end" in args and args["start"] > args["end"]:
            raise ValueError("End date precedes start date.")
    if model in SEARCH:
        allowed.add("q")
        if "q" in args:
            needle = text(args["q"], "query", required=True, maximum=100)
            query = query.filter(or_(*(col.icontains(needle, autoescape=True) for col in SEARCH[model])))
    if hasattr(model, "currency") or model is Payment:
        allowed.add("currency")
        if "currency" in args:
            column = Invoice.currency if model is Payment else model.currency
            query = query.filter(column == choice(args["currency"], PRECISIONS, "currency"))
    if set(args) - allowed or any(len(args.getlist(k)) != 1 for k in args):
        raise ValueError("Unknown, unsupported or repeated search filter.")
    if "id" in args:
        query = query.filter(model.id == integer(args["id"], "id", 1))
    limit = integer(args.get("limit", 25), "limit", 1, 100)
    after = integer(args.get("after", 0), "after")
    rows = query.filter(model.id > after).order_by(model.id).limit(limit + 1).all()
    taxes = default_taxes() if model is Product else None
    results = [_project(row, taxes) for row in rows[:limit]]
    if resource == "quotes":
        attach_quote_links(results)
    return {
        "items": results,
        "next": results[-1]["id"] if len(rows) > limit else None,
        "as_of": business_today().isoformat(),
    }
