"""Customer and product integration identities. Never match by a mutable display name."""
from flask import abort, g, jsonify, request
from sqlalchemy import or_

from . import api_protocol
from .access import org_id, scoped
from .extensions import db
from .models import Customer, Organization, Product
from .services import as_utc, catalog_record, default_taxes
from .validation import CUSTOMER, PRODUCT, choice, object_data, text


def identities(model):
    return ("external_id", "sku") if model is Product else ("external_id",)


def identity(value, key):
    value = text(value, key, maximum=128)
    if not value.isprintable():
        raise ValueError("Use a single line for identifiers.")
    return value or None


def details(row, taxes=None):
    result = catalog_record(row, company_taxes=taxes)
    workspace = g.get("workspace_api_key")
    # Keep legacy browser records identical to billing snapshots when no
    # integration IDs exist. The Workspace contract includes nullable IDs.
    for key in identities(type(row)):
        value = getattr(row, key)
        if workspace or value is not None:
            result[key] = value
    if workspace:
        result.update(archived=row.archived, updated_at=as_utc(row.updated_at or row.created_at))
    return result


def listing(model):
    filing = choice(request.args.get("filing", "active"), ("active", "archived", "all"), "folder")
    query = scoped(model)
    if filing != "all":
        query = query.filter(model.archived == (filing == "archived"))
    search = api_protocol.search()
    cols = {name: getattr(model, name) for name in identities(model)}
    if model is Customer and "sku" in request.args:
        raise ValueError("SKU applies to products only.")
    for name, col in cols.items():
        if name in request.args:
            value = identity(request.args[name], name)
            if not value:
                raise ValueError("Specify a nonempty identifier.")
            query = query.filter(col == value)
    if search:
        keys = [model.name, *cols.values()]
        keys.extend((Customer.contact, Customer.email) if model is Customer else (Product.description,))
        query = query.filter(or_(*(col.icontains(search, autoescape=True) for col in keys)))
    cols.update(id=model.id, name=model.name, updated_at=db.func.coalesce(model.updated_at, model.created_at))
    cols.update({"price": Product.price} if model is Product else {"email": Customer.email})
    rows = api_protocol.listing(query.order_by(model.name, model.id), model, cols)
    taxes = default_taxes() if model is Product else None
    return jsonify([details(row, taxes) for row in rows])


def write(kind, data, row=None, *, mode="save"):
    from .api import save_catalog_entry
    model, schema = (Customer, CUSTOMER) if kind == "customer" else (Product, PRODUCT)
    many = mode == "bulk"
    inputs = data.get("items") if many else [data]
    if many and (set(data) != {"items"} or not isinstance(inputs, list) or not 1 <= len(inputs) <= 100):
        raise ValueError("Provide 1–100 records in items.")
    marker = api_protocol.retry(data)
    if marker and marker.records:
        lookup = {r.id: r for r in scoped(model).filter(model.id.in_(marker.records))}
        if len(lookup) != len(marker.records):
            abort(409, "An original record is unavailable.")
        result = [details(lookup[rid]) for rid in marker.records]
        return jsonify(result if many else result[0])
    insert = mode == "save" and row is None
    if mode != "save":
        # Serialize competing upserts for this workspace, then lock matches.
        db.session.scalar(db.select(Organization.id).where(Organization.id == org_id()).with_for_update())
    keys = identities(model)
    records, seen = [], set()
    for source in inputs:
        item = object_data(source)
        refs = {k: identity(item[k], k) for k in keys if k in item}
        if mode != "save":
            if set(item) - set(schema) - set(keys):
                raise ValueError("Unknown import field.")
            filters = [getattr(model, k) == v for k, v in refs.items() if v]
            if not filters or not all(refs.values()):
                raise ValueError("Supply external_id or a product SKU. Do not clear identifiers in upserts.")
            matches = scoped(model).filter(or_(*filters)).order_by(model.id).with_for_update().all()
            if len(matches) > 1:
                abort(409, "The external ID and SKU identify different records.")
            row = matches[0] if matches else None
            if row and any(getattr(row, k) not in (None, v) for k, v in refs.items()):
                abort(409, "An identifier conflicts with the existing record.")
        if row and (row.id in seen or row.archived):
            abort(409, "Record repeated in batch or archived.")
        saved = save_catalog_entry(kind, model, schema, item, row)
        for k, v in refs.items():
            setattr(saved, k, v)
        db.session.flush()
        records.append(saved)
        seen.add(saved.id)
    api_protocol.record(marker, [r.id for r in records])
    result = [details(r) for r in records]
    db.session.commit()
    return jsonify(result if many else result[0]), 201 if insert else 200
