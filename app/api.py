"""Authenticated endpoints for settings, catalogues and draft editing."""

import re
from decimal import Decimal

from flask import Blueprint, abort, g, jsonify, request
from flask_login import current_user
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, joinedload

from . import api_protocol, directory
from .access import audit, org_id, owned, require_module, require_write, scoped
from .extensions import db, login_manager
from .i18n import translate
from .models import (
    BusinessProfile, Customer, DocumentTemplate, Invoice, InvoiceSequence, Organization, Payment, Product, TaxRate,
)
from .services import (
    catalog_record, create_draft, draft_contact, draft_update, get_invoice, get_profile, logo_bytes,
    attach_quote_links, compact_summaries, payment_dict, profile_details, serialize_invoice, summary, workspace_document,
)
from .validation import (
    BRANDING, CUSTOMER, PRODUCT, PROFILE, QUOTE_DEFAULTS, business_country, choice, fields, integer,
    named_taxes, object_data, text,
)

bp = Blueprint("api", __name__, url_prefix="/api")


@bp.before_request
def authorize():
    if not current_user.is_authenticated:
        return login_manager.unauthorized()
    if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
        require_write()


def payload():
    return object_data(request.get_json())


def version_check(invoice, data):
    if integer(data.get("version"), "version", 1) != invoice.version:
        abort(409, "This invoice changed in another session. Reload before saving.")


def must_be(invoice, state):
    if invoice.filing == "trash" or (state == "draft" and invoice.filing == "archived"):
        abort(409, "Restore this document first.")
    if invoice.state != state:
        abort(409, f"This action requires a document in the {state} state.")


def commit_invoice(invoice):
    db.session.commit()
    return jsonify(workspace_document(invoice))


_SEQUENCE_FIELDS = {"invoice": "next_number", "quote": "quote_next_number"}


def _advance_numbers(data):
    # Lock the same rows used by next_number, always in the same order.
    # A stale settings tab must never roll back a number already allocated.
    for kind, key in _SEQUENCE_FIELDS.items():
        if key not in data:
            continue
        requested = integer(data[key], key, minimum=1, maximum=999_999_999)
        sequence = scoped(InvoiceSequence).filter_by(kind=kind).with_for_update().one()
        if requested <= sequence.value:
            abort(409, translate(request.headers.get("X-UI-Language", "en"),
                "The sequence has advanced. Reload settings and choose a higher number.",
                "Die Nummerierung ist weitergelaufen. Lade die Einstellungen neu und wähle eine höhere Nummer.",
                "La numérotation a avancé. Rechargez les paramètres et choisissez un numéro plus élevé.",
                "La numerazione è avanzata. Ricarica le impostazioni e scegli un numero più alto."))
        sequence.value = requested - 1


@bp.route("/profile", methods=["GET", "PUT"])
def profile():
    if request.method == "PUT":
        require_write(owner=True)
        data = payload()
        business = scoped(BusinessProfile).with_for_update().one()
        template = scoped(DocumentTemplate).one()
        details = {**profile_details(business.details), **data}
        if "country" in data:
            details["country"] = business_country(data["country"])
        business.details = fields(details, {**PROFILE, **QUOTE_DEFAULTS}, required=True)
        # A settlement IBAN belongs to the company, never to the printable invoice.
        from .bank import settlement_account
        business.details["statement_iban"] = settlement_account(
            business.details["iban"], details.get("statement_iban", ""))
        logo_bytes(business.details["logo"])
        _advance_numbers(data)
        db.session.get(Organization, org_id()).name = business.details["name"]
        if "branding" in data:
            template.settings = fields({**template.settings, **object_data(data["branding"])}, BRANDING)
        if business.details["country"] != "CH" and template.settings.get("swiss_qr"):
            template.settings = {**template.settings, "swiss_qr": False}
        if data.get("check_invoice_setup") is True:
            _check_invoice_setup(business.details, template.settings)
        audit("profile_updated")
        db.session.commit()
    numbers = {_SEQUENCE_FIELDS[row.kind]: row.value + 1 for row in scoped(InvoiceSequence)}
    return jsonify({**get_profile(), **numbers})


def _check_invoice_setup(details, branding):
    """Check the same QR settings as a real draft, without allocating an invoice number."""
    from stdnum import iban
    from .swiss import payment_slip

    account = details["iban"]
    if account and not iban.is_valid(account):
        raise ValueError(translate(details["language"],
            "Check the IBAN or leave it blank for now.",
            "Prüfe die IBAN oder lass das Feld vorerst leer.",
            "Vérifiez l’IBAN ou laissez le champ vide pour le moment.",
            "Controlla l’IBAN oppure lascia il campo vuoto per ora."))
    if branding.get("swiss_qr"):
        payment_slip({
            "business": details, "currency": details["currency"], "branding": branding,
            "number": details["prefix"] + "0001", "language": details["language"],
            "totals": {"balance": "1.00"},
        }, validate_only=True)


def _tax_rates():
    return scoped(TaxRate).order_by(TaxRate.rate, TaxRate.id)


def _set_default_taxes(data):
    if set(data) == {"default_id"}:  # Older clients select a single rate.
        values = [] if data["default_id"] is None else [data["default_id"]]
    elif set(data) == {"default_ids"} and isinstance(data["default_ids"], list):
        values = data["default_ids"]
    else:
        abort(422, "Choose the default tax rates.")
    if len(values) > 10:
        abort(422, "Choose up to 10 tax rates.")
    selected = {integer(value, "tax rate", 1) for value in values}
    if len(selected) != len(values):
        abort(422, "Choose each tax rate only once.")
    rates = _tax_rates().all()
    defaults = [row for row in rates if row.id in selected]
    if len(defaults) != len(selected):
        abort(404)
    named_taxes([{"name": row.name, "rate": str(row.rate)} for row in defaults])
    for row in rates:
        row.is_default = row.id in selected
    audit("tax_default_changed", details={"ids": sorted(selected)})
    result = [catalog_record(row) for row in rates]
    db.session.commit()
    return jsonify(result)


@bp.route("/tax-rates", methods=["GET", "POST", "PUT"])
@bp.delete("/tax-rates/<int:rate_id>")
def tax_rates(rate_id=None):
    if request.method in {"GET", "HEAD"}:
        return jsonify([catalog_record(row) for row in _tax_rates()])
    require_write(owner=True)
    # Serialize changes, including the first two rates created concurrently.
    scoped(BusinessProfile).with_for_update().one()
    if rate_id is not None:
        db.session.delete(owned(TaxRate, rate_id))
        audit("tax_rate_deleted", details={"id": rate_id})
        db.session.commit()
        return jsonify(ok=True)
    data = payload()
    if request.method == "PUT":
        return _set_default_taxes(data)
    value = named_taxes([data])[0]
    percentage = Decimal(value["rate"])
    same_rate = scoped(TaxRate).filter_by(rate=percentage)
    if any(row.name.casefold() == value["name"].casefold() for row in same_rate):
        abort(409, translate(request.headers.get("X-UI-Language", "en"),
            "This tax rate already exists.", "Dieser Steuersatz existiert bereits.",
            "Ce taux existe déjà.", "Questa aliquota esiste già."))
    rate = TaxRate(organization_id=org_id(), name=value["name"], rate=percentage,
                   is_default=scoped(TaxRate).first() is None)
    db.session.add(rate)
    audit("tax_rate_added")
    db.session.commit()
    return jsonify(catalog_record(rate)), 201


@bp.route("/customers", methods=["GET", "POST"], defaults={"kind": "customer"})
@bp.route("/products", methods=["GET", "POST"], defaults={"kind": "product"})
@bp.route("/customers/<int:record_id>", methods=["GET", "PUT", "DELETE"], defaults={"kind": "customer"})
@bp.route("/products/<int:record_id>", methods=["GET", "PUT", "DELETE"], defaults={"kind": "product"})
def catalog(kind, record_id=None):
    model, schema = (Customer, CUSTOMER) if kind == "customer" else (Product, PRODUCT)
    record = owned(model, record_id) if record_id is not None else None
    if request.method in {"GET", "HEAD"}:
        if record:
            return jsonify(directory.details(record))
        return directory.listing(model)
    if request.method == "DELETE":
        return _file_catalog(kind, record, archived=True)
    if record and record.archived:
        abort(409, translate(request.headers.get("X-UI-Language", "en"),
            "Restore this entry before editing.", "Stelle den Eintrag vor dem Bearbeiten wieder her.",
            "Restaurez cette entrée avant de la modifier.", "Ripristina questa voce prima di modificarla."))
    return directory.write(kind, payload(), record)


@bp.post("/customers/upsert", defaults={"kind": "customer", "mode": "upsert"})
@bp.post("/products/upsert", defaults={"kind": "product", "mode": "upsert"})
@bp.post("/customers/bulk", defaults={"kind": "customer", "mode": "bulk"})
@bp.post("/products/bulk", defaults={"kind": "product", "mode": "bulk"})
def import_catalog(kind, mode):
    require_module(kind + "s")
    return directory.write(kind, payload(), mode=mode)


@bp.post("/customers/<int:record_id>/restore", defaults={"kind": "customer"})
@bp.post("/products/<int:record_id>/restore", defaults={"kind": "product"})
def restore_catalog(kind, record_id):
    # This endpoint only changes the folder. Restoring never rewrites contact
    # details, product tax choices or issued document snapshots.
    record = owned(Customer if kind == "customer" else Product, record_id)
    return _file_catalog(kind, record, archived=False)


def _file_catalog(kind, record, *, archived):
    updated = scoped(type(record)).filter_by(id=record.id, archived=not archived).update(
        {"archived": archived}, synchronize_session=False)
    if updated:
        action = "archived" if archived else "restored"
        audit(f"{kind}_{action}", details={"id": record.id})
    db.session.commit()
    return jsonify(ok=True)


def _save_catalog(kind, model, schema, data, record=None):
    record = save_catalog_entry(kind, model, schema, data, record)
    db.session.commit()
    return jsonify(catalog_record(record)), (201 if request.method == "POST" else 200)


def save_catalog_entry(kind, model, schema, data, record=None):
    """Persist a validated catalog entry within the caller's transaction."""
    created = record is None
    if record:
        defaults = catalog_record(record)
    else:
        defaults = {}
        if kind == "customer" and not {"country", "currency"} <= data.keys():
            profile = profile_details(scoped(BusinessProfile).one().details)
            defaults = {key: profile[key] for key in ("country", "currency")}
        record = model(organization_id=org_id())
        db.session.add(record)
    if kind == "product" and {"tax", "taxes"} & data.keys():
        # A scalar override replaces the previous named selection. Null restores
        # live company defaults. Omitting both leaves a saved product untouched.
        defaults.update(tax="0", taxes=[])
    values = fields({**defaults, **data}, schema, required=True)
    if kind == "product":
        taxes, tax = values.pop("taxes"), values.pop("tax")
        if "tax" in data or "taxes" in data:
            record.taxes = taxes or None
            record.tax = None if not taxes and "tax" in data and data["tax"] is None else Decimal(tax)
    for key, value in values.items():
        setattr(record, key, Decimal(value) if key == "price" else value)
    db.session.flush()
    audit(f"{kind}_saved", details={"id": record.id, "created": created})
    return record


@bp.post("/invoices/<int:invoice_id>/customers")
def draft_customer(invoice_id):
    """Save a new billing contact without granting customer management."""
    must_be(get_invoice(invoice_id), "draft")
    data = payload()
    if set(data) - CUSTOMER.keys():
        abort(422, "Only new customer details are accepted.")
    return _save_catalog("customer", Customer, CUSTOMER, data)


@bp.post("/invoices/<int:invoice_id>/customers/search")
def draft_customer_search(invoice_id):
    """A bounded picker, without directory listing, pagination or arbitrary ID lookups."""
    must_be(get_invoice(invoice_id), "draft")
    data = payload()
    q = text(data.get("query"), "search", maximum=254)
    matches = []
    if len(q) >= 2:
        keys = (Customer.name, Customer.contact, Customer.email)
        matches = scoped(Customer).filter_by(archived=False).filter(or_(
            *(column.icontains(q, autoescape=True) for column in keys)
        )).order_by(Customer.name, Customer.id).limit(8).all()
    if "id" in data:
        selected = integer(data["id"], "customer", 1)
        record = next((row for row in matches if row.id == selected), None)
        if record is None:
            abort(404)
        return jsonify(catalog_record(record))
    return jsonify([{"id": row.id, "name": row.name, "city": row.city, "email": row.email}
                    for row in matches])


def by_customer(query):
    if request.args.get("customer_id"):
        query = query.filter(Invoice.customer_id == integer(request.args["customer_id"], "customer", 1))
    return query


@bp.get("/payments")
def payments():
    rows = by_customer(scoped(Payment).join(Invoice).filter(
        Invoice.organization_id == org_id()
    )).options(joinedload(Payment.invoice).load_only(
        Invoice.number, Invoice.customer, Invoice.currency,
    )).order_by(Payment.date.desc(), Payment.id.desc())
    search = api_protocol.search()
    if search:
        rows = rows.filter(or_(*(c.icontains(search, autoescape=True) for c in (
            Invoice.number, Invoice.customer["name"].as_string(), Payment.reference, Payment.method))))
    if "invoice_id" in request.args:
        rows = rows.filter(Payment.invoice_id == integer(request.args["invoice_id"], "invoice", 1))
    from sqlalchemy.orm import aliased
    correction = aliased(Payment)
    changed = db.func.coalesce(db.select(correction.created_at).where(
        correction.organization_id == org_id(), correction.reverses_id == Payment.id
    ).correlate(Payment).scalar_subquery(), Payment.created_at)
    rows = api_protocol.listing(rows, Payment, dict(id=Payment.id, updated_at=changed,
                                                     date=Payment.date, amount=Payment.amount))
    if not g.get("workspace_api_key"):
        return jsonify([payment_dict(row) for row in rows])
    from .services import as_utc
    return jsonify([{**payment_dict(row), "updated_at": as_utc(
        row.reversal.created_at if row.reversal else row.created_at)} for row in rows])


@bp.get("/invoices")
def invoices():
    kind = choice(request.args.get("kind", "invoice"), ("invoice", "quote"), "document type")
    filing = choice(request.args.get("filing", "active"), ("active", "archived", "trash", "all"), "filing")
    rows = by_customer(scoped(Invoice).filter_by(kind=kind)).options(
        defer(Invoice.business), defer(Invoice.branding),
    ).order_by(Invoice.id.desc())
    if filing != "all":
        rows = rows.filter(Invoice.filing == filing)
    search = api_protocol.search()
    if search:
        rows = rows.filter(or_(*(c.icontains(search, autoescape=True) for c in (
            Invoice.number, Invoice.customer["name"].as_string(), Invoice.options["reference"].as_string()))))
    if "state" in request.args:
        rows = rows.filter_by(state=choice(request.args["state"], ("draft", "issued", "cancelled"), "state"))
    rows = api_protocol.listing(rows, Invoice, dict(id=Invoice.id, number=Invoice.number, updated_at=Invoice.updated_at,
        issue_date=Invoice.issue_date, due_date=Invoice.due_date, total=Invoice.total))
    documents = compact_summaries(rows) if request.args.get("view") == "compact" else [summary(row) for row in rows]
    if kind == "quote":
        attach_quote_links(documents)
    return jsonify(documents)


@bp.post("/invoices")
def new_invoice():
    data = payload()
    kind = choice(data.get("kind", "invoice"), ("invoice", "quote"), "document type")
    marker = api_protocol.retry(data)
    if marker and marker.records:
        return jsonify(serialize_invoice(get_invoice(marker.records[0])))
    key = data.get("client_id")
    if key is None and marker:
        key = marker.request_hash
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,64}", key):
        raise ValueError("Provide a unique client_id.")
    contact = draft_contact(data["customer_id"], lock=True) if "customer_id" in data else None

    def replay(existing):
        require_module(existing.kind + 's')
        if existing.kind != kind or (contact is not None and existing.customer_id != contact.id):
            abort(409, "This draft belongs to a different document or customer.")
        if marker:
            api_protocol.record(marker, [existing.id])
            db.session.commit()
        return jsonify(serialize_invoice(existing))

    existing = scoped(Invoice).filter_by(client_id=key).first()
    if existing:
        return replay(existing)
    try:
        invoice = create_draft(kind, client_id=key, customer=contact)
        if "items" in data:
            draft_update(invoice, {k: v for k, v in data.items() if k not in ("client_id", "customer_id", "kind")})
        api_protocol.record(marker, [invoice.id])
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        existing = scoped(Invoice).filter_by(client_id=key).first()
        if existing:
            return replay(existing)
        raise
    return jsonify(serialize_invoice(invoice)), 201


@bp.route("/invoices/<int:invoice_id>", methods=["GET", "PUT"])
def single_invoice(invoice_id):
    invoice = get_invoice(invoice_id)
    if request.method in {"GET", "HEAD"}:
        return jsonify(workspace_document(invoice))
    must_be(invoice, "draft")
    data = payload()
    version_check(invoice, data)
    totals = draft_update(invoice, data)
    if request.headers.get("X-Joju-Autosave") == "1":
        db.session.flush()
        version = invoice.version
        db.session.commit()
        return jsonify(version=version, totals=totals)
    return commit_invoice(invoice)


# The lifecycle and uploads routes share this blueprint's authorization hook.
from . import lifecycle, reminders, uploads  # noqa: E402,F401
