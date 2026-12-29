"""Company purchase receipts and exports, separate from issued payment receipts."""
import hashlib
import re
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

from babel.dates import get_month_names
from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request, send_file, stream_with_context
from flask_login import current_user, login_required
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from .access import audit, can_access, limited, membership, org_id, require_module, require_write, scoped
from .extensions import db, limiter
from .finance import PRECISIONS, money, number
from .i18n import business_today, translate
from .models import AuditEvent, Membership, Organization, Receipt, User
from .receipt_reader import CATEGORIES, extract, jpeg, read_page
from .reports import _ZipBuffer
from .services import get_profile
from .validation import choice, integer, iso_date, object_data, text

bp = Blueprint("receipts", __name__)
TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/heic": "heic",
         "application/pdf": "pdf"}
PAGE_SIZE = 30
MAX_FILE = 12 * 1024 * 1024


@bp.before_request
@login_required
def authorize():
    membership()
    if request.method not in {"GET", "HEAD"}:
        require_write()


def organization():
    return db.session.get(Organization, org_id())


def visible():
    rows = scoped(Receipt)
    return rows.filter_by(uploaded_by=current_user.id) if limited() else rows


def _filtered():
    """The uploader can only narrow the authenticated company or personal scope."""
    rows = visible()
    uploader = request.args.get("uploaded_by")
    if uploader:
        if membership().role not in {"owner", "viewer"}:
            abort(403)
        rows = rows.filter_by(uploaded_by=integer(uploader, "employee", 1))
    return rows


def _uploader_names():
    # Only include people who actually submitted a receipt here. Departures
    # and subsequent access changes do not change the original attribution.
    if limited():
        return {}
    users = visible().join(User, Receipt.uploaded_by == User.id).with_entities(
        User.id, User.name,
    ).distinct().order_by(User.name, User.id)
    return dict(users.all())


def receipt(row_id):
    return visible().filter_by(id=row_id).first_or_404()


def serialize(row, names=None, *, has_expense=None):
    data = dict(id=row.id, version=row.version, filename=row.filename, pages=row.pages,
                merchant=row.merchant, day=row.day.isoformat() if row.day else "",
                period=row.period or "", category=row.category, source=row.source, note=row.note,
                amount=number(row.amount) if row.amount is not None else "",
                vat=number(row.vat) if row.vat is not None else "",
                currency=row.currency, archived=row.archived, pdf=row.mime == "application/pdf")
    if can_access("expenses"):
        if has_expense is None:
            from .expenses import receipt_linked

            has_expense = db.session.scalar(db.select(receipt_linked(row.id)))
        data["has_expense"] = has_expense
    if not limited():
        name = (names or {}).get(row.uploaded_by)
        data["uploader"] = name if name is not None else db.session.scalar(
            db.select(User.name).where(User.id == row.uploaded_by))
        if membership().role == "editor":
            # Legacy full editors may see all receipts but remove only their own.
            data["can_delete"] = row.uploaded_by == current_user.id
    return data


def labels(lang):
    return {k: translate(lang, *v) for k, v in CATEGORIES.items()}


@bp.get("/receipts")
def receipts():
    profile = get_profile()
    lang = profile["language"]
    return render_template("receipts.html", categories=labels(lang), today=business_today(),
                           months=get_month_names("wide", locale=lang),
                           ai_available=bool(current_app.config["OPENAI_API_KEY"]),
                           ai_active=organization().receipt_ai, max_mb=MAX_FILE // 1024 ** 2)


@bp.put("/api/receipts/preferences")
def preferences():
    require_write(owner=True)
    enabled = object_data(request.get_json()).get("ai")
    if type(enabled) is not bool or (enabled and not current_app.config["OPENAI_API_KEY"]):
        abort(400)
    organization().receipt_ai = enabled
    audit("receipt_ai", details={"enabled": enabled})
    db.session.commit()
    return jsonify(ai=enabled)


def _period(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d{3}-(?:0[1-9]|1[012])", value):
        raise ValueError("Choose a year and month.")
    return value


def selection(key):
    rows = _filtered()
    if key == "archive":
        return rows.filter_by(archived=True)
    rows = rows.filter_by(archived=False)
    if key == "all":
        return rows
    if key == "unfiled":
        return rows.filter_by(period=None)
    if re.fullmatch(r"[1-9]\d{3}", key):
        return rows.filter(Receipt.period.startswith(key + "-"))
    return rows.filter_by(period=_period(key))


@bp.get("/api/receipts")
def listing():
    keys = _filtered().with_entities(Receipt.period, Receipt.archived, func.count(Receipt.id))
    counts = {"all": 0, "unfiled": 0, "archive": 0}
    for period, archived, n in keys.group_by(Receipt.period, Receipt.archived):
        if archived:
            counts["archive"] += n
            continue
        counts["all"] += n
        if period:
            counts[period] = n
            counts[period[:4]] = counts.get(period[:4], 0) + n
        else:
            counts["unfiled"] += n
    rows = selection(request.args.get("folder", "all"))
    search = request.args.get("q", "").strip()[:120]
    if search:
        rows = rows.filter(or_(*(col.icontains(search, autoescape=True) for col in
                                (Receipt.merchant, Receipt.filename, Receipt.note))))
    total = rows.count()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(integer(request.args.get("page", 1), "page", 1), pages)
    rows = rows.order_by(Receipt.id.desc()).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    names = _uploader_names()
    if can_access("expenses"):
        from .expenses import receipt_linked

        records = [serialize(r, names, has_expense=linked) for r, linked in rows.add_columns(receipt_linked())]
    else:
        records = [serialize(r, names) for r in rows]
    result = dict(counts=counts, page=page, pages=pages, total=total, rows=records)
    if membership().role in {"owner", "viewer"}:
        result["uploaders"] = [{"id": uid, "name": name} for uid, name in names.items()] if len(names) > 1 else []
    return jsonify(result)


@bp.post("/api/receipts")
@limiter.limit("60 per minute")
def upload():
    row, duplicate, fallback = store_upload(request.files.get("file"))
    if duplicate:
        if limited() and row.uploaded_by != current_user.id:
            return jsonify(duplicate=True)
        return jsonify(duplicate=True, receipt=serialize(row))
    return jsonify(duplicate=False, receipt=serialize(row), fallback=fallback), 201


def _lock_writer(module):
    """Revalidate grants after releasing the database connection for OCR."""
    grant = Membership.query.filter_by(organization_id=org_id(), user_id=current_user.id)
    if db.engine.dialect.name == "sqlite":
        grant.update({"role": Membership.role}, synchronize_session=False)
    member = grant.with_for_update().populate_existing().first()
    if member is None:
        abort(403)
    require_write()
    require_module(module)
    return member


def store_upload(file, *, via_expense=False):
    """Store the original once. Callers apply their own visibility rules to duplicates."""
    module = "expenses" if via_expense else "receipts"
    require_write()
    require_module(module)
    use_ai = not via_expense and organization().receipt_ai and bool(current_app.config["OPENAI_API_KEY"])
    row, duplicate, fallback = store_evidence(
        file, uid=current_user.id, via_expense=via_expense, use_ai=use_ai, lock_writer=lambda: _lock_writer(module),
    )
    if not duplicate:
        db.session.commit()
    return row, duplicate, fallback


def store_evidence(file, *, uid, lock_writer, use_ai, via_expense=False):
    """Share format checks, OCR and deduplication. Caller commits the final transaction."""
    if not file or not file.filename:
        raise ValueError("Choose a receipt.")
    raw = file.read(MAX_FILE + 1)
    if not 0 < len(raw) <= MAX_FILE:
        raise ValueError("Choose a file up to 12 MB.")
    digest = hashlib.sha256(raw).hexdigest()
    existing = scoped(Receipt).filter_by(digest=digest).first()
    if existing:
        return existing, True, False
    oid = org_id()
    # Free the DB connection while recognizing the receipt.
    db.session.commit()
    result = extract(raw, use_ai)
    name = file.filename.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    stem = re.sub(r"[^\w .()-]", "_", name).strip(". ")[:180] or "Receipt"
    lock_writer()
    receipt = Receipt(organization_id=oid, uploaded_by=uid, via_expense=via_expense, digest=digest, content=raw,
                      filename=stem + "." + TYPES[result["mime"]], **result)
    try:
        db.session.add(receipt)
        db.session.flush()
        if db.engine.dialect.name == "sqlite":
            # SQLite can recycle the highest deleted row ID. The insert holds
            # the write lock and its generated ID is above all existing rows.
            # Keep a stale tab's URL/version from targeting a later receipt.
            last_deleted = scoped(AuditEvent).filter_by(action="receipt_deleted").with_entities(
                func.max(AuditEvent.details["receipt"].as_integer())
            ).scalar()
            if last_deleted and receipt.id <= last_deleted:
                receipt.id = last_deleted + 1
                db.session.flush()
        audit("receipt_uploaded", details={"receipt": receipt.id})
    except IntegrityError:
        db.session.rollback()
        lock_writer()
        existing = scoped(Receipt).filter_by(digest=digest).first()
        if not existing:
            raise
        return existing, True, False
    return receipt, False, use_ai and receipt.source != "openai"


@bp.post("/api/receipts/<int:row_id>/find-date")
@limiter.limit("20 per minute")
def find_date(row_id):
    # A local suggestion only. The original and any manual corrections stay intact.
    raw = receipt(row_id).content
    db.session.commit()
    day = extract(raw, allow_ai=False)["day"]
    return jsonify(day=day.isoformat() if day else "")


def _amount(value, code):
    if value in (None, ""):
        return None
    if not code:
        raise ValueError("Choose a currency for the amount.")
    return money(str(value).strip().replace("’", "").replace("'", "").replace(",", "."), code)


@bp.put("/api/receipts/<int:row_id>")
def edit(row_id):
    row = receipt(row_id)
    form = object_data(request.get_json())
    if integer(form.get("version"), "version", 1) != row.version:
        abort(409, "The record changed. Reload to continue.")
    if "archived" in form:
        if type(form["archived"]) is not bool:
            abort(400)
        row.archived = form["archived"]
        action = "archived" if row.archived else "restored"
    else:
        if row.archived:
            abort(409)
        row.merchant = text(form.get("merchant", row.merchant), "merchant")
        row.note = text(form.get("note", row.note), "note", maximum=1000)
        row.category = choice(form.get("category", row.category), CATEGORIES, "category")
        code = choice(form.get("currency", row.currency), ["", *PRECISIONS], "currency")
        for key in ("amount", "vat"):
            existing = getattr(row, key)
            # An incomplete scan may suggest amounts without a currency. Keep them
            # unchanged when filing by month, without silently assuming CHF.
            if not code and not row.currency and existing is not None and (
                    key not in form or form[key] == number(existing)):
                continue
            setattr(row, key, _amount(form.get(key, existing), code))
        row.currency = code
        if row.vat is not None and (row.amount is None or row.vat > row.amount):
            raise ValueError("VAT cannot exceed the total.")
        if "period" in form:
            row.period = _period(form["period"]) if form["period"] else None
            if row.day and row.day.isoformat()[:7] != row.period:
                row.day = None
        if "day" in form:
            row.day = iso_date(form["day"], "receipt") if form["day"] else None
            if row.day:
                period = row.day.isoformat()[:7]
                if "period" in form and row.period and row.period != period:
                    raise ValueError("The date must match the selected month.")
                row.period = period
        row.source = "manual"
        action = "updated"
    audit("receipt_" + action, details={"receipt": row.id})
    db.session.commit()
    return jsonify(serialize(row))


@bp.delete("/api/receipts/<int:row_id>")
def delete_receipt(row_id):
    # Serialize with concurrent membership changes, including a demotion
    # from administrator to an employee who can see only their own uploads.
    member = _lock_writer("receipts")
    query = scoped(Receipt).filter_by(id=row_id)
    if member.role != "owner":
        query = query.filter_by(uploaded_by=current_user.id)
    row = query.with_for_update().first_or_404()
    form = object_data(request.get_json())
    if integer(form.get("version"), "version", 1) != row.version:
        abort(409, "The record changed. Reload to continue.")
    # Older versions also logged the digest, filing month and source. Preserve
    # who did what and when, without retaining those receipt attributes.
    scoped(AuditEvent).filter(
        AuditEvent.action.in_(("receipt_uploaded", "receipt_archived", "receipt_restored", "receipt_updated")),
        AuditEvent.details["receipt"].as_integer() == row.id,
    ).update({"details": {"receipt": row.id}}, synchronize_session=False)
    audit("receipt_deleted", details={"receipt": row.id})
    db.session.delete(row)  # The original resides in the same versioned row.
    db.session.commit()
    return "", 204


@bp.get("/receipts/<int:row_id>/original")
def original(row_id):
    return download_original(receipt(row_id))


def download_original(row):
    return send_file(BytesIO(row.content), as_attachment=True, download_name=row.filename,
                     mimetype="application/octet-stream", conditional=False)


@bp.get("/receipts/<int:row_id>/preview")
def preview(row_id):
    row = receipt(row_id)
    page = integer(request.args.get("page", 1), "page", 1, row.pages)
    image, _, _, _ = read_page(row.content, page - 1, 1350)
    return Response(jpeg(image), mimetype="image/jpeg")


def _export_rows():
    args = request.args
    if not (args.get("start") or args.get("end")):
        return selection(args.get("folder", "all"))
    start, end = iso_date(args.get("start"), "start"), iso_date(args.get("end"), "end")
    if end < start:
        raise ValueError("The end date must be on or after the start date.")
    # Month-only records are included in any range overlapping their month.
    return selection(args.get("folder", "all")).filter(Receipt.period.is_not(None), or_(Receipt.day.between(start, end),
        db.and_(Receipt.day.is_(None), Receipt.period.between(start.isoformat()[:7], end.isoformat()[:7]))))


def _path(row):
    folder = row.period.replace("-", "/") if row.period else "Unfiled"
    name = secure_filename(row.merchant)[:70] or "receipt"
    day = row.day.isoformat() if row.day else row.period or "undated"
    return f"{folder}/{day}_{name}_{row.id}.{TYPES[row.mime]}"


def _index(rows, lang):
    from .workbooks import workbook
    categories = labels(lang)

    def t(*args):
        return translate(lang, *args)
    headings = [
        "ID", t("Month", "Monat", "Mois", "Mese"), t("Date", "Datum", "Date", "Data"),
        t("Merchant", "Händler", "Fournisseur", "Fornitore"), t("Category", "Kategorie", "Catégorie", "Categoria"),
        t("Currency", "Währung", "Devise", "Valuta"), t("Total", "Total", "Total", "Totale"),
        t("VAT", "MWST", "TVA", "IVA"), t("Note", "Notiz", "Note", "Nota"),
        t("File", "Datei", "Fichier", "File"), t("Original name", "Originalname", "Nom original", "Nome originale"),
        "SHA-256",
    ]
    names = _uploader_names()
    if names:
        headings.append(t("Uploaded by", "Hochgeladen von", "Importé par", "Caricato da"))

    def values():
        for r in rows:
            line = [r.id, r.period or "", r.day, r.merchant, categories[r.category],
                    r.currency, r.amount, r.vat, r.note, _path(r), r.filename, r.digest]
            if names:
                line.append(names[r.uploaded_by])
            yield line

    return workbook(t("Receipts", "Belege", "Justificatifs", "Giustificativi"), headings, values())


@bp.get("/receipts/export.<extension>")
@limiter.limit("12 per minute")
def export(extension):
    if extension not in ("xlsx", "zip"):
        abort(404)
    # Keep the Excel index and streamed originals consistent if another
    # session removes a receipt during an export.
    if db.engine.dialect.name == "sqlite":
        connection = db.session.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN")
    query = _export_rows().order_by(Receipt.period, Receipt.day, Receipt.id).with_for_update(read=True)
    rows = query.all()  # The original binary column is deferred.
    if not rows:
        abort(404, "No receipts match the selected period.")
    index = _index(rows, get_profile()["language"])
    label = request.args.get("folder", "all")
    if request.args.get("start"):
        label = f'{request.args["start"]}_{request.args["end"]}'
    if request.args.get("uploaded_by"):
        label += f"_employee_{rows[0].uploaded_by}"
    name = "receipts_" + secure_filename(label)[:40] + "." + extension
    if extension == "xlsx":
        return send_file(BytesIO(index), as_attachment=True, download_name=name)

    oid = org_id()
    # A workspace request commits API activity before the response streams.
    # Freeze names and IDs now, then read one original at a time in the stream.
    originals = [(row.id, row.digest, _path(row)) for row in rows]

    def archive():
        output = _ZipBuffer()
        with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=True) as bundle:
            bundle.writestr("receipts.xlsx", index)
            yield from output.drain()
            for receipt_id, digest, path in originals:
                content = db.session.execute(
                    db.select(Receipt.content).where(Receipt.id == receipt_id, Receipt.organization_id == oid,
                                                     Receipt.digest == digest)
                ).scalar_one()
                bundle.writestr(path, content)
                del content
                yield from output.drain()
        yield from output.drain()

    return Response(stream_with_context(archive()), mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Accel-Buffering": "no",
    })


@bp.get("/api/receipts/export-count")
def export_count():
    return jsonify(count=_export_rows().count())
