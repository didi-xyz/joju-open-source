"""Application services shared by UI, JSON routes and restricted PDF rendering."""

import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from flask import abort, current_app, g
from sqlalchemy import String, cast, exists, update
from sqlalchemy.orm import aliased, defer

from .access import audit, can_access, limited, membership, org_id as current_org_id, owned, require_module, scoped
from .extensions import db
from .finance import PRECISIONS, ZERO, calculate, money, number, percent
from .i18n import DEFAULT_DATE_FORMAT, business_today, country_currency, document_title
from .models import (
    Attachment, BusinessProfile, Customer, DocumentTemplate, Invoice, InvoiceItem,
    InvoiceRevision, InvoiceSequence, Membership, Organization, Payment, Product,
    PublicLink, TaxRate, User, utc_timestamp, utcnow,
)
from .payment_service import manual_credits
from .swiss import document_reference
from .validation import (
    BRANDING, CUSTOMER, ITEM, OPTIONS, PRODUCT, PROFILE, QUOTE_DEFAULTS, SWISS_STYLE,
    choice, combined_rate, fields, integer, iso_date, object_data,
)


def new_business(name, company, email, password, language="en", *, country="CH", branding=None, password_hash=None):
    """Provision a verified business owner. Public signups must prove email ownership first."""
    user = User(name=name, email=email, email_verified_at=utcnow())
    if password_hash is None:
        user.set_password(password)
    else:
        user.password_hash = password_hash
    organization = Organization(name=company)
    db.session.add_all([organization, user])
    db.session.flush()
    oid = organization.id
    style = branding or (SWISS_STYLE if country == "CH" else BRANDING)
    db.session.add_all([
        Membership(organization_id=oid, user_id=user.id, role="owner"),
        BusinessProfile(organization_id=oid, details={
            **PROFILE, **QUOTE_DEFAULTS, "name": company, "email": email, "language": language,
            "country": country, "currency": country_currency(country),
        }),
        DocumentTemplate(organization_id=oid, settings=style.copy()),
        InvoiceSequence(organization_id=oid, kind="invoice"),
        InvoiceSequence(organization_id=oid, kind="quote"),
    ])
    db.session.flush()
    return user, oid


def profile_details(details):
    # Before separate quote settings existed, both document types used the
    # same values. Keep the old defaults until the business edits them.
    return {
        **PROFILE,
        **{key: details.get(key.removeprefix("quote_"), default) for key, default in QUOTE_DEFAULTS.items()},
        **details,
    }


def get_profile():
    details = profile_details(scoped(BusinessProfile).one().details)
    branding = {**BRANDING, **scoped(DocumentTemplate).one().settings}
    if details["country"] != "CH":
        branding["swiss_qr"] = False
    return {**details, "branding": branding, "role": membership().role}


def _draft_branding(branding, business):
    """Both the company and the editable sender must be Swiss to add a payment slip."""
    if branding.get("swiss_qr"):
        if business.get("country") != "CH" or scoped(BusinessProfile).one().details.get("country") != "CH":
            return {**branding, "swiss_qr": False}
    return branding


def get_invoice(invoice_id):
    return owned(Invoice, invoice_id)


QUOTE_KEY_PREFIX = "quote:"


def conversion_key(quote_id):
    # The colon is reserved by the draft endpoint. The existing tenant-scoped
    # unique constraint gives concurrent conversions the same replay semantics.
    return f"{QUOTE_KEY_PREFIX}{quote_id}"


def ready_quote_count():
    """Only show a dashboard shortcut for accepted quotes still awaiting billing."""
    if not can_access("quotes") or not can_access("invoices") or membership().role == "viewer":
        return 0
    billed = aliased(Invoice)
    return scoped(Invoice).filter_by(kind="quote", state="issued", filing="active").filter(
        Invoice.options["quote_decision"].as_string() == "accepted",
        ~exists().where(
            billed.organization_id == Invoice.organization_id,
            billed.kind == "invoice",
            billed.client_id == QUOTE_KEY_PREFIX + cast(Invoice.id, String),
        ),
    ).count()


def attach_quote_links(documents):
    """Resolve a page of quotes in one query, only for authorized workspace views."""
    quotes = {conversion_key(doc["id"]): doc for doc in documents if doc["kind"] == "quote"}
    if not quotes:
        return
    today = business_today().isoformat()
    for doc in quotes.values():
        if doc["state"] == "issued":
            doc["quote_stage"] = doc.get("quote_decision") or ("expired" if doc["due_date"] < today else "awaiting")
    if not can_access("invoices"):
        return
    rows = scoped(Invoice).filter_by(kind="invoice").with_entities(
        Invoice.client_id, Invoice.id, Invoice.number, Invoice.state, Invoice.filing,
    ).filter(Invoice.client_id.in_(list(quotes)))
    for row in rows:
        doc = quotes[row.client_id]
        doc["linked_invoice"] = {"id": row.id, "number": row.number, "state": row.state, "filing": row.filing}
        if doc["state"] == "issued":
            doc["quote_stage"] = "invoiced" if row.state == "issued" else "invoice_draft"


def workspace_document(invoice):
    """Private navigation links stay out of PDFs, public shares and integrations."""
    doc = serialize_invoice(invoice)
    if (invoice.kind == "invoice" and invoice.state == "issued" and invoice.filing == "active"
            and membership().role == "owner"):
        from .automations import billing_status
        doc["billing"] = billing_status(invoice)
    if invoice.kind == "quote":
        from .quote_review import signature_details
        attach_quote_links([doc])
        signature = signature_details(invoice)
        if signature:
            doc["quote_signature"] = signature
    elif (invoice.client_id or "").startswith(QUOTE_KEY_PREFIX) and can_access("quotes"):
        quote_id = int(invoice.client_id.removeprefix(QUOTE_KEY_PREFIX))
        quote = scoped(Invoice).filter_by(kind="quote", id=quote_id).with_entities(
            Invoice.id, Invoice.number).one_or_none()
        if quote:
            doc["source_quote"] = {"id": quote.id, "number": quote.number}
    return doc


def logo_bytes(url):
    if not url:
        return None
    if url == "/static/forma.png":
        path = Path(current_app.static_folder, "forma.png")
        return path.read_bytes() if path.is_file() else None
    match = re.fullmatch(r"/api/logos/([1-9][0-9]{0,8})", url)
    if not match:
        raise ValueError("Select a logo from your business uploads.")
    oid = g.get("public_logo_org") or current_org_id()
    logo = Attachment.query.filter_by(
        id=int(match[1]), organization_id=oid, invoice_id=None,
    ).first()
    if logo is None:
        raise ValueError("Logo unavailable.")
    return logo.content


def default_taxes():
    rows = scoped(TaxRate).filter_by(is_default=True).order_by(TaxRate.rate, TaxRate.id)
    return [{"name": row.name, "rate": number(row.rate)} for row in rows]


def catalog_record(record, *, company_taxes=None):
    if isinstance(record, Customer):
        return {"id": record.id, **{key: getattr(record, key) for key in CUSTOMER}}
    if isinstance(record, Product):
        tax, taxes = record.tax, record.taxes or []
        if tax is None:
            taxes = company_taxes if company_taxes is not None else default_taxes()
            tax = combined_rate(taxes)
        return {"id": record.id, **{key: getattr(record, key) for key in PRODUCT},
                "price": number(record.price), "tax": number(tax), "taxes": taxes, "inherit_tax": record.tax is None}
    return {"id": record.id, "name": record.name, "rate": number(record.rate),
            "is_default": record.is_default}


def payment_dict(payment):
    invoice = payment.invoice
    return {
        "id": payment.id, "invoice_id": invoice.id, "number": invoice.number,
        "customer_name": (invoice.customer or {}).get("name", ""),
        "amount": format(payment.amount, f".{PRECISIONS[invoice.currency]}f"),
        "currency": invoice.currency, "date": payment.date.isoformat(),
        "method": payment.method, "reference": payment.reference,
        "reverses_id": payment.reverses_id, "reversed": payment.reversal is not None,
    }


def get_payment(payment_id):
    payment = owned(Payment, payment_id)
    if payment.invoice.organization_id != payment.organization_id:
        abort(404)
    return payment_dict(payment)


def status_fields(invoice, today=None):
    """Keep the original priority-based status for existing clients.

    Payment progress and lateness are independent. Both include reminder fees.
    """
    status = invoice.state
    payment_state = None
    overdue = False
    if invoice.state == "issued":
        if invoice.delivery_status != "unsent":
            status = invoice.delivery_status
        if invoice.kind == "invoice":
            if invoice.balance <= 0:
                status = payment_state = "paid"
            else:
                payment_state = "partial" if invoice.received > 0 else "open"
                overdue = invoice.due_date < (today or business_today())
                if overdue:
                    status = "overdue"
                elif payment_state == "partial":
                    status = "partial"
    return {"status": status, "payment_state": payment_state, "is_overdue": overdue}


def as_utc(value):
    return utc_timestamp(value).isoformat()


def compact_summaries(query):
    """Project list fields in SQL so addresses and long terms stay in the database."""
    rows = query.options(defer(Invoice.customer), defer(Invoice.options)).add_columns(
        Invoice.customer["name"].as_string(), Invoice.options["payment_reference"],
        Invoice.options["quote_decision"].as_string(),
    )
    result = []
    for doc, name, reference, decision in rows:
        options = {}
        if reference is not None:
            options["payment_reference"] = reference
        if decision is not None:
            options["quote_decision"] = decision
        result.append(_summary(doc, {"name": name} if name is not None else None, options))
    return result


def summary(invoice, *, compact=False):
    customer, options = invoice.customer, invoice.options
    if compact:
        # Only list the fields needed to identify, search and reconcile a row.
        # Fetch full addresses and document terms when opening the document.
        customer = {"name": customer.get("name", "")} if customer else None
        options = {key: options[key] for key in ("payment_reference", "quote_decision") if key in options}
    return _summary(invoice, customer, options)


def _summary(invoice, customer, options):
    precision = PRECISIONS[invoice.currency]
    return {
        "id": invoice.id, "kind": invoice.kind, "number": invoice.number,
        "reminder_count": invoice.reminder_count or 0,
        "version": invoice.version, "state": invoice.state, **status_fields(invoice),
        "filing": invoice.filing,
        "customer": customer, "delivery_status": invoice.delivery_status,
        "issue_date": invoice.issue_date.isoformat(), "due_date": invoice.due_date.isoformat(),
        "currency": invoice.currency, "updated_at": as_utc(invoice.updated_at),
        **options,
        "totals": {
            "total": format(invoice.total_due, f".{precision}f"),
            "paid": format(invoice.received, f".{precision}f"),
            "balance": format(invoice.balance, f".{precision}f"),
            **({
                "invoice_total": format(invoice.total, f".{precision}f"),
                "reminder_fees": format(invoice.reminder_fees, f".{precision}f"),
            } if invoice.reminder_count or invoice.credited else {}),
            **({
                "credited": format(invoice.credited, f".{precision}f"),
                "refunded": format(invoice.refunded, f".{precision}f"),
                "refundable": format(invoice.refundable, f".{precision}f"),
            } if invoice.credited else {}),
        },
    }


def item_dict(item):
    values = {key: getattr(item, key) for key in ITEM}
    values["taxes"] = item.taxes or []
    return {key: number(value) if isinstance(value, Decimal) else value for key, value in values.items()}


def invoice_attachments(invoice):
    """Only expose files belonging to this document and its issuing company."""
    return [a for a in invoice.attachments
            if a.organization_id == invoice.organization_id and a.invoice_id == invoice.id]


def serialize_invoice(invoice, *, original=False):
    oid = invoice.organization_id
    include_payments = not g.get("membership") or can_access("payments")
    replacement = InvoiceRevision.query.filter_by(organization_id=oid, original_id=invoice.id).first()
    revision = InvoiceRevision.query.filter_by(organization_id=oid, replacement_id=invoice.id).first()
    branding = {**BRANDING, **invoice.branding}
    if invoice.state == "draft":
        branding = _draft_branding(branding, invoice.business)
    data = {
        **summary(invoice), "business": invoice.business, "branding": branding,
        "discount": number(invoice.discount), "shipping": number(invoice.shipping),
        "items": [item_dict(item) for item in invoice.items],
        "attachments": [
            {"id": a.id, "name": a.name, "url": f"/api/attachments/{a.id}",
             "append_to_pdf": a.append_to_pdf, "page_count": a.page_count}
            for a in invoice_attachments(invoice)
        ],
        "payments": [payment_dict(p) for p in invoice.payments if p.organization_id == oid] if include_payments else [],
        "history": [
            {"action": e.action, "created_at": as_utc(e.created_at), "detail": e.details.get("detail", "")}
            for e in invoice.history if e.organization_id == oid
            and (include_payments or e.action not in {"payment", "payment_reversed", "refund_recorded"})
        ],
        "revises_id": revision.original_id if revision else None,
        "revision_id": replacement.replacement_id if replacement else None,
        "active_link": PublicLink.query.filter_by(
            organization_id=oid, invoice_id=invoice.id, revoked=False,
        ).filter(PublicLink.expires_at > utcnow()).first() is not None,
    }
    if (not original and invoice.state == "issued" and invoice.filing != "trash"
            and data["payments"] and g.get("membership") and g.membership.role == "owner"):
        data["correctable_payment_ids"] = [row.id for row in manual_credits(invoice).with_entities(Payment.id)]
    if invoice.state == "draft":
        data.setdefault("date_format", DEFAULT_DATE_FORMAT)
    totals = calculate(data, invoice.paid)
    if invoice.reminder_count or invoice.credited:
        if not original:
            totals.update(data["totals"])
        elif invoice.credited:
            # The issued lines and VAT stay intact. Payment slips and previews
            # must request only the remaining principal, never the credited sum
            # or fees that live on separate reminders.
            due = max(Decimal(0), invoice.total - invoice.credited - invoice.paid)
            totals.update(credited=data["totals"]["credited"], refundable=data["totals"]["refundable"],
                          balance=format(due, f".{PRECISIONS[invoice.currency]}f"))
            if not due:
                data.update(status="paid", payment_state="paid", is_overdue=False)
        elif invoice.state == "issued" and invoice.paid == invoice.total:
            data.update(status="paid", payment_state="paid", is_overdue=False)
    data["totals"] = totals
    if invoice.kind == "invoice":
        data["payment_reference"] = document_reference(data)
    return data


def record_issuance(invoice):
    """Freeze the reference alongside the original terms, including in sample workspaces."""
    if invoice.kind == "invoice":
        reference = document_reference({
            "number": invoice.number, "branding": invoice.branding, "business": invoice.business,
        })
        options = {**invoice.options, "payment_reference": reference}
        if invoice.branding.get("swiss_qr"):
            # Older issued invoices already identify the debtor on the slip.
            options["open_qr_payer"] = True
        invoice.options = options
    invoice.state = "issued"
    audit("issued", invoice=invoice)


def next_number(kind, prefix):
    """Increment under a database row lock. A rollback releases the number."""
    oid = current_org_id()
    while True:
        value = db.session.scalar(
            update(InvoiceSequence)
            .where(InvoiceSequence.organization_id == oid, InvoiceSequence.kind == kind)
            .values(value=InvoiceSequence.value + 1)
            .returning(InvoiceSequence.value)
            .execution_options(synchronize_session=False)
        )
        result = f"{prefix}{value:04d}"
        if not scoped(Invoice).filter_by(kind=kind, number=result).first():
            return result


def default_data(kind):
    profile = get_profile()
    today = business_today()
    options = {**OPTIONS, **{key: profile[key] for key in OPTIONS if key in profile}}
    if kind == "quote":
        options.update({key.removeprefix("quote_"): profile[key] for key in QUOTE_DEFAULTS})
        options["payment_instructions"] = ""
    return {
        **options,
        "title": document_title(kind, profile["language"]),
        "business": fields(profile, PROFILE), "branding": profile["branding"],
        "issue_date": today.isoformat(), "due_date": (today + timedelta(days=options["terms"])).isoformat(),
        "currency": profile["currency"], "items": [], "customer": None,
        "discount": "0", "shipping": "0",
    }


def resolve_products(items):
    """Load catalogue defaults once, before validation can turn a missing price into zero."""
    if not isinstance(items, list) or len(items) > 1000:
        raise ValueError("Provide up to 1,000 line items.")
    lines = [dict(object_data(raw)) for raw in items]
    refs = set()
    for line in lines:
        if line.get("product_id") is not None:
            line["product_id"] = integer(line["product_id"], "product", 1)
            refs.add(line["product_id"])
    products = {}
    if refs and can_access("products"):
        products = {row.id: row for row in scoped(Product).filter(Product.id.in_(refs))}
        if products.keys() != refs:
            abort(404)
    company = None
    for line in lines:
        product = products.get(line.get("product_id"))
        if product is not None:
            for key in ("name", "description", "unit", "price"):
                if key not in line:
                    line[key] = number(product.price) if key == "price" else getattr(product, key)
            if line["price"] in (None, ""):
                raise ValueError("Provide a price or omit it to use the catalogue price.")
        # A scalar override (including zero) replaces named rates. An explicit
        # empty list is an opt-out. Never merge a changed rate into a snapshot.
        if "tax" in line or "taxes" in line:
            continue
        if product is not None and product.tax is not None:
            line.update(tax=number(product.tax), taxes=product.taxes or [])
        else:
            if company is None:
                company = default_taxes()
            line.update(tax=number(combined_rate(company)), taxes=company)
    return lines


def clean_document(data, *, existing_customer_id=None):
    """Validate embedded foreign keys without replacing immutable snapshot fields."""
    object_data(data)
    result = fields(data, OPTIONS)
    result["currency"] = currency = choice(data.get("currency"), PRECISIONS, "currency")
    result["business"] = fields(data.get("business"), PROFILE)
    logo_bytes(result["business"]["logo"])
    result["branding"] = _draft_branding(fields(data.get("branding"), BRANDING), result["business"])
    customer = data.get("customer")
    if customer is not None:
        cleaned = fields({"country": result["business"]["country"], "currency": currency,
                          **object_data(customer)}, CUSTOMER)
        if customer.get("id"):
            record = owned(Customer, integer(customer["id"], "customer", 1))
            # Staff can reuse active billing contacts. An archived contact may
            # stay on its original document, but cannot be linked to a new one.
            if record.archived and record.id != existing_customer_id and not can_access("customers"):
                abort(404)
            cleaned["id"] = record.id
        customer = cleaned
    result["customer"] = customer
    result["issue_date"] = iso_date(data.get("issue_date"), "issue").isoformat()
    result["due_date"] = iso_date(data.get("due_date"), "due").isoformat()
    result["shipping"] = number(money(data.get("shipping"), currency))
    result["discount"] = number(percent(data.get("discount")) if result["discount_type"] == "percent"
                                else money(data.get("discount"), currency))
    result["items"] = [fields(item, ITEM) for item in resolve_products(data.get("items"))]
    result["totals"] = calculate(result)
    return result


def preview(data):
    object_data(data)
    kind = choice(data.get("kind", "invoice"), ("invoice", "quote"), "document type")
    existing_customer_id = None
    if data.get("id"):
        invoice = get_invoice(integer(data["id"], "invoice", 1))
        require_module(invoice.kind + "s")
        if invoice.state != "draft":
            return serialize_invoice(invoice, original=True)
        existing_customer_id = invoice.customer_id
        base = {"number": invoice.number, "kind": invoice.kind, "id": invoice.id}
    else:
        base = {"number": "", "kind": kind, "id": None}
    source = data if all(k in data for k in ("business", "branding", "currency", "due_date", "issue_date", "items")) else {**default_data(kind), **data}
    return {**clean_document(source, existing_customer_id=existing_customer_id), **base, "status": "draft",
            "payments": [], "attachments": [], "history": [], "delivery_status": "unsent"}


def draft_update(invoice, changes):
    """Merge editable fields without loading audit, payment, link or attachment data."""
    data = {
        "date_format": DEFAULT_DATE_FORMAT, **invoice.options, "business": invoice.business,
        "branding": invoice.branding, "customer": invoice.customer, "currency": invoice.currency,
        "issue_date": invoice.issue_date.isoformat(), "due_date": invoice.due_date.isoformat(),
        "discount": number(invoice.discount), "shipping": number(invoice.shipping), **changes,
    }
    if "items" not in changes:
        data["items"] = [item_dict(item) for item in invoice.items]
    return apply_document(invoice, data)


def apply_document(invoice, data):
    """Persist only explicitly accepted fields. Recompute totals on every write."""
    # Billing details are a document snapshot. Editing the snapshot never
    # changes the customer record. Product linking still needs catalog access.
    if not can_access("products") and isinstance(data.get("items"), list):
        known = {item.product_id for item in invoice.items}
        for item in data["items"]:
            if isinstance(item, dict) and item.get("product_id") and (
                    not isinstance(item["product_id"], int) or item["product_id"] not in known):
                item["product_id"] = None
    data = clean_document(data, existing_customer_id=invoice.customer_id)
    if invoice.id and limited():
        # Retain the payment details approved on this draft. A new document
        # receives these only from company defaults or a saved source document.
        if (any(data["business"].get(k, "") != invoice.business.get(k, "")
                for k in ("iban", "bic", "bank", "payment_instructions"))
                or data["payment_instructions"] != invoice.options.get("payment_instructions", "")):
            abort(403, "Ask an administrator to change payment details.")
    invoice.business = data["business"]
    invoice.branding = data["branding"]
    invoice.customer = data["customer"]
    invoice.customer_id = (data["customer"] or {}).get("id")
    invoice.issue_date = date.fromisoformat(data["issue_date"])
    invoice.due_date = date.fromisoformat(data["due_date"])
    invoice.currency = data["currency"]
    invoice.discount = Decimal(data["discount"])
    invoice.shipping = Decimal(data["shipping"])
    invoice.total = Decimal(data["totals"]["total"])
    invoice.options = {key: data[key] for key in OPTIONS}
    invoice.updated_at = utcnow()  # Also bump version when only item rows changed.
    # Rows are private to this document. Reuse them by position so a notes edit
    # does not delete and reinsert every line on each autosave.
    rows = invoice.items
    for idx, item in enumerate(data["items"]):
        if idx == len(rows):
            rows.append(InvoiceItem(organization_id=invoice.organization_id, position=idx))
        row = rows[idx]
        for key, value in item.items():
            if key in {"price", "tax", "quantity", "discount"}:
                value = Decimal(value)
            elif key == "taxes" and not value:
                value = None
            if getattr(row, key) != value:
                setattr(row, key, value)
    del rows[len(data["items"]):]
    return data["totals"]


def draft_contact(customer_id, *, lock=False):
    """Direct selection requires directory access, unlike the bounded editor picker."""
    require_module("customers")
    query = scoped(Customer).filter_by(id=integer(customer_id, "customer", 1), archived=False)
    return (query.with_for_update() if lock else query).first_or_404()


def create_draft(kind, client_id=None, source=None, *, customer=None, initial=None):
    choice(kind, ("invoice", "quote"), "document type")
    require_module(kind + "s")
    defaults = default_data(kind)
    data = defaults.copy()
    if initial is not None:
        # Internally prepared lines still pass through apply_document. Avoid
        # allocating and validating an empty draft before the real document.
        data.update(initial)
    elif source:
        data.update(serialize_invoice(source))
        if source.customer_id and not can_access("customers") and owned(Customer, source.customer_id).archived:
            # A duplicate or correction keeps the historical address without
            # adding a new relationship to an archived directory entry.
            data["customer"] = {**data["customer"], "id": None}
        data["issue_date"] = defaults["issue_date"]
        if kind != source.kind:
            data["title"] = document_title(kind, data["language"])
            for key in ("terms", "notes", "conditions", "payment_instructions"):
                data[key] = defaults[key]
            if kind == "invoice":
                # Prices and customer details belong to the agreement. The
                # seller's account and QR settings must be current at billing.
                data["business"] = defaults["business"]
                data["branding"] = {**data["branding"], **{
                    key: defaults["branding"][key] for key in ("swiss_qr", "show_payment", "paper")
                }}
                if data["customer"]:
                    data["terms"] = data["customer"].get("terms", data["terms"])
        data["due_date"] = (business_today() + timedelta(days=data["terms"])).isoformat()
    elif customer is not None:
        data["customer"] = catalog_record(customer)
        data["currency"] = customer.currency
        # A quote's validity period is independent of the customer's payment terms.
        if kind == "invoice":
            data["terms"] = customer.terms
            issue = date.fromisoformat(data["issue_date"])
            data["due_date"] = (issue + timedelta(days=customer.terms)).isoformat()
    invoice = Invoice(
        organization_id=current_org_id(), kind=kind, client_id=client_id,
        number=next_number(kind, defaults["business"]["quote_prefix" if kind == "quote" else "prefix"]),
        paid=ZERO,
    )
    apply_document(invoice, data)
    db.session.add(invoice)
    db.session.flush()
    if source and source.kind == "quote" and kind == "invoice":
        audit("from_quote", invoice=invoice)
    else:
        audit("duplicated" if source else "created", invoice=invoice,
              details={"detail": source.number} if source else None)
    return invoice
