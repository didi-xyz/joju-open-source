"""Download an account and its founding companies as one private, streamed ZIP."""

import csv
from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from itertools import chain
import json
import re
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from flask import Response, abort, current_app, g, stream_with_context
from flask_login import current_user
from jinja2 import TemplateError
from sqlalchemy.orm import selectinload, with_loader_criteria
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

from .extensions import db
from .i18n import business_today, request_language
from .models import (
    Attachment, Invoice, InvoiceItem, InvoiceReminder, Membership, OIDCIdentity,
    Organization, Payment, Receipt, User, utc_timestamp, utcnow,
)
from .reports import _ZipBuffer, safe_cell

# Only exported fields are selected. Adding a credential column later cannot
# silently put it in a download. File content is handled separately.
_RECORDS = {
    "Company": {
        "business_profiles": "details",
        "document_templates": "settings",
        "tax_rates": "name rate is_default",
        "invoice_sequences": "kind value",
        "company_mailboxes": "address host port sent_host templates allow_staff version",
        "company_mail_senders": "address host port sent_host",
        "bookkeeper_invitations": "email role permissions created_by accepted_by expires_at accepted_at revoked_at",
        "memberships": "user_id role permissions",
    },
    "Directory": {
        "customers": "name contact email phone address postal_code city country tax_id terms currency archived external_id updated_at",
        "products": "name description unit price tax taxes archived external_id sku updated_at",
    },
    "Sales": {
        "invoices": "kind number client_id version state filing delivery_status customer_id customer business branding "
                    "issue_date due_date currency discount shipping total paid reminder_count reminder_fees fees_paid credited refunded "
                    "options updated_at",
        "invoice_items": "invoice_id product_id position name description unit price quantity tax taxes discount",
        "invoice_reminders": "invoice_id level issued_on due_date title body fee previous_fees received credited",
        "credit_notes": "invoice_id date version number reason amount tax lines taxes balance refundable",
        "refunds": "invoice_id date version amount method reference refundable",
        "invoice_revisions": "original_id replacement_id reason",
        "attachments": "invoice_id name mime_type append_to_pdf page_count",
        "quote_reviews": "invoice_id sha256",
        "quote_signatures": "review_id link_id name email consent sha256",
        "document_deliveries": "invoice_id reminder_id sender recipient additional_to subject sent_at sent_copy status cc bcc failures dsn_requested",
        "public_links": "invoice_id expires_at revoked",
    },
    "Payments": {
        "payments": "invoice_id date method amount reference reverses_id",
        "bank_imports": "actor_id kind account currency skipped count applied_count rows",
        "bank_postings": "import_id payment_id gross",
        "bank_identifiers": "posting_id digest",
    },
    "Expenses": {
        "expenses": "label supplier category amount vat currency start_date end_date frequency anchor_day receipt_id "
                    "note voided version",
        "receipts": "uploaded_by via_expense filename mime digest pages merchant day period currency amount vat "
                    "category source note archived version",
    },
    "Payroll": {
        "employees": "number details archived version",
        "payslips": "employee_id created_by period_end revision snapshot cost voided_at voided_by reason",
        "generated_payslips": "employee_id created_by period_end snapshot",
        "payslip_deliveries": "payslip_id generated_id sender status last_id",
    },
    "Projects": {
        "projects": "name customer status budget_minutes version",
        "time_entries": "project_id user_id day description billable seconds started_at invoice_id version",
    },
    "Automations": {
        "automation_settings": "paused rules version",
        "invoice_schedules": "source_id next_date anchor months auto_issue last_month enabled version",
        "invoice_followups": "invoice_id owner_id next_date days last_level level",
        "inbox_snoozes": "invoice_id document_version until",
        "assistant_requests": "key_id action payload state result_id",
        "api_keys": "created_by name can_issue can_reconcile scope can_manage last_used_at revoked_at expires_at "
                    "permissions max_amount limit_currency recent_activity",
        "partner_clients": "name identifier revoked_at",
        "partner_grants": "client key_id access_expires",
        "api_mutations": "key_id records",
        "api_expenses": "key_id expense_id",
        "api_invoices": "key_id invoice_id",
        "mcp_grants": "key_id expires_at",
        "webhook_endpoints": "created_by host events version",
        "webhook_deliveries": "endpoint_id event_id event_type status attempts last_code delivered_at replays",
    },
    "Activity": {"audit_events": "invoice_id actor_id action details"},
}
_CSV = {"customers", "products", "tax_rates", "invoices", "invoice_items", "payments", "expenses", "receipts",
        "projects", "time_entries", "payslips", "generated_payslips", "employees"}
_PRIVATE = re.compile(r"(?:^|_)(?:password|credential|token|secret|hash|digest|binding|challenge|claim)(?:$|_)", re.I)


def founding_memberships(user_id):
    from .invitations import BookkeeperInvitation

    invitation = db.select(BookkeeperInvitation.id).where(
        BookkeeperInvitation.accepted_by == user_id,
        BookkeeperInvitation.organization_id == Membership.organization_id,
    ).exists()
    return Membership.query.filter_by(user_id=user_id, role="owner").filter(~invitation)


def _value(value):
    if isinstance(value, datetime):
        return utc_timestamp(value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError("Unexpected record type in account export.")


def _json(value):
    return json.dumps(value, default=_value, ensure_ascii=False, allow_nan=False)


def _public_fields(value):
    """Audit details and other JSON columns can contain internal retry hashes."""
    if isinstance(value, dict):
        return {k: _public_fields(v) for k, v in value.items() if not _PRIVATE.search(k)}
    if isinstance(value, list):
        return [_public_fields(v) for v in value]
    return value


def _cell(value):
    if isinstance(value, (dict, list)):
        value = _json(value)
    if isinstance(value, str):
        return safe_cell(value)
    if isinstance(value, (date, Decimal)):
        return _value(value)
    return value


def _records(oid, table_name, fields):
    table = db.metadata.tables[table_name]
    keys = [key for key in ("id", "organization_id", "created_at") if key in table.c]
    statement = db.select(*(table.c[key] for key in keys + fields.split())).where(table.c.organization_id == oid)
    if table_name == "memberships":
        statement = statement.join(User, User.id == table.c.user_id).add_columns(User.name, User.email)
    elif table_name == "payments":
        statement = statement.outerjoin(Invoice, db.and_(
            Invoice.organization_id == oid, Invoice.id == table.c.invoice_id,
        )).add_columns(Invoice.number.label("invoice_number"), Invoice.currency)
    return statement.order_by(*table.primary_key.columns).execution_options(yield_per=32)


def _ledger(table, data):
    # Keep the spreadsheets useful without requiring users to unpack JSON
    # fields. Adjacent JSON files preserve every field of the original record.
    if table == "invoices":
        customer = data.pop("customer") or {}
        for field in ("branding", "business", "options", "client_id"):
            data.pop(field)
        data["customer_name"] = customer.get("name", "")
        data["outstanding"] = (data["total"] + data["reminder_fees"] - data["paid"] - data["fees_paid"]
                               if data["kind"] == "invoice" and data["state"] == "issued" else None)
    elif table == "employees":
        person = data.pop("details")
        for key in ("name", "email", "address", "job", "start_date", "end_date", "pay_type", "salary", "hourly_rate"):
            data[key] = person.get(key)
    elif table in ("payslips", "generated_payslips"):
        snapshot = data.pop("snapshot")
        data["employee_name"] = snapshot.get("employee", {}).get("name")
        pay = snapshot.get("pay", {})
        for key in ("start", "gross", "deducted", "net", "reimbursement", "payout", "note"):
            data[key] = pay.get(key)
    return data


def _write_rows(bundle, output, path, statement, *, spreadsheet=None):
    # Stream one query at a time. No whole-table list, persistent export file
    # or growing string buffer, even when there are years of audit events.
    rows = db.session.execute(statement).mappings()
    first = next(rows, None)
    if first is None:
        return 0  # Keep zero counts in the manifest, without dozens of empty files.
    count = 0
    with bundle.open(path, "w", force_zip64=True) as dest:
        if spreadsheet:
            line = StringIO(newline="")
            writer = csv.writer(line)
            dest.write(b"\xef\xbb\xbf")
        else:
            dest.write(b"[\n")
        for row in chain((first,), rows):
            data = {key: _public_fields(v) if isinstance(v, (list, dict)) else v for key, v in row.items()}
            if spreadsheet:
                line.seek(0)
                line.truncate()
                ledger = _ledger(spreadsheet, data)
                if not count:
                    writer.writerow(ledger.keys())
                writer.writerow(_cell(v) for v in ledger.values())
                dest.write(line.getvalue().encode())
            else:
                if count:
                    dest.write(b",\n")
                dest.write(_json(data).encode())
            count += 1
            if count % 32 == 0:
                yield from output.drain()
        if not spreadsheet:
            dest.write(b"\n]\n")
    yield from output.drain()
    return count


def _slug(value, fallback="document"):
    return secure_filename(value or "")[:50].rstrip("._") or fallback


def _originals(oid):
    from .quote_review import QuoteReview
    from .receipts import TYPES

    for model in (Receipt, Attachment, QuoteReview):
        rows = model.query.filter_by(organization_id=oid).order_by(model.id).yield_per(1)
        for row in rows:
            if model is Receipt:
                period = row.period if re.fullmatch(r"\d{4}-\d{2}", row.period or "") else None
                folder = period.replace("-", "/") if period else "Unfiled"
                name = _slug(row.merchant, "receipt")
                yield f"Expenses/Receipts/{folder}/{row.id}_{name}.{TYPES.get(row.mime, 'bin')}", row.content
            elif model is Attachment:
                folder = f"Sales/Attachments/{row.invoice_id}" if row.invoice_id else "Company/Logos"
                name = _slug(row.name.rsplit(".", 1)[0])
                yield f"{folder}/{row.id}_{name}.{TYPES.get(row.mime_type, 'bin')}", row.content
            else:
                yield f"Sales/Quotes/Originals/{row.invoice_id}_review_{row.id}.pdf", row.pdf


def _signed_copy(doc, review, signature):
    from .quote_review import _accepted_copy

    with _accepted_copy(doc, review, signature) as response:
        response.direct_passthrough = False
        return response.get_data()


def _documents(oid):
    from .credit_notes import credit_pdf
    from .models import CreditNote
    from .payroll import GeneratedPayslip, Payslip
    from .quote_review import QuoteReview, QuoteSignature
    from .reminders import pdf_bytes
    from .rendering import render_invoice_pdf
    from .salary_pdf import render_slip

    # Load only this company's children, even if a historical foreign key
    # erroneously points to a parent in another workspace.
    docs = Invoice.query.filter_by(organization_id=oid).options(
        selectinload(Invoice.items), with_loader_criteria(InvoiceItem, InvoiceItem.organization_id == oid),
        with_loader_criteria(Payment, Payment.organization_id == oid),
        with_loader_criteria(Attachment, Attachment.organization_id == oid),
    ).order_by(Invoice.id)
    for doc in docs.yield_per(1):
        name = f"{doc.issue_date}_{doc.id}_{_slug(doc.number)}"
        folder = "Quotes" if doc.kind == "quote" else "Invoices"
        period = doc.issue_date.strftime("%Y/%m")
        yield f"Sales/{folder}/{period}/{name}.pdf", render_invoice_pdf, (doc,)
        if doc.credited:
            for note in CreditNote.query.filter_by(organization_id=oid, invoice_id=doc.id):
                yield f"Sales/Credits/{note.date:%Y/%m}/{note.id}_{name}.pdf", credit_pdf, (doc, note)
        if doc.reminder_count:
            for item in InvoiceReminder.query.filter_by(organization_id=oid, invoice_id=doc.id):
                yield f"Sales/Reminders/{period}/{name}_{item.level}.pdf", pdf_bytes, (doc, item)
        if doc.kind == "quote":
            signed = QuoteReview.query.join(QuoteSignature, QuoteSignature.review_id == QuoteReview.id).filter(
                QuoteReview.organization_id == oid, QuoteReview.invoice_id == doc.id,
                QuoteSignature.organization_id == oid).add_entity(QuoteSignature).first()
            if signed:
                yield f"Sales/Quotes/Signed/{name}.pdf", _signed_copy, (doc, *signed)
        for payment in doc.payments:
            if payment.organization_id == oid and not payment.reverses_id and not payment.reversal:
                yield (f"Payments/Receipts/{payment.date.year}/{payment.id}_{name}.pdf",
                       _payment_pdf, (doc, payment))
    for model, category in ((Payslip, "Recorded"), (GeneratedPayslip, "Generated")):
        for slip in model.query.filter_by(organization_id=oid).order_by(model.id).yield_per(1):
            folder = "Voided" if getattr(slip, "voided_at", None) else category
            period = slip.period_end.strftime("%Y/%m")
            yield f"Payroll/{period}/{folder}/{slip.employee_id}_{slip.id}.pdf", render_slip, (slip,)


def _payment_pdf(doc, payment):
    from .rendering import render_pdf
    from .services import payment_dict, serialize_invoice

    return render_pdf(serialize_invoice(doc, original=True), payment=payment_dict(payment))


def _company(bundle, output, member):
    oid = member.organization_id
    company = db.session.get(Organization, oid)
    root = f"Companies/{oid}_{_slug(company.name, 'company')}/"
    summary = {"id": oid, "folder": root, "records": {}, "originals": 0, "pdfs": 0, "pdf_unavailable": []}
    bundle.writestr(root + "Company/organization.json", _json({
        "id": oid, "name": company.name, "created_at": company.created_at, "receipt_ai": company.receipt_ai,
    }))
    for section, records in _RECORDS.items():
        for table, fields in records.items():
            path = root + section + "/" + table
            statement = _records(oid, table, fields)
            count = yield from _write_rows(bundle, output, path + ".json", statement)
            summary["records"][table] = count
            if count and table in _CSV:
                yield from _write_rows(bundle, output, path + ".csv", statement, spreadsheet=table)
    for path, content in _originals(oid):
        bundle.writestr(root + path, content, compress_type=ZIP_STORED)
        summary["originals"] += 1
        del content
        yield from output.drain()
    for path, render, args in _documents(oid):
        try:
            content = render(*args)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, HTTPException,
                TemplateError, OSError):
            # A malformed legacy draft cannot block access to every other
            # record. Its original inputs and files are already in the archive.
            summary["pdf_unavailable"].append(path)
            continue
        bundle.writestr(root + path, content, compress_type=ZIP_STORED)
        summary["pdfs"] += 1
        del content
        yield from output.drain()
    return summary


def _profile(user):
    from .agreements import Acceptance
    from .trust import ContactRequest

    memberships = db.session.query(
        Membership.organization_id, Organization.name, Membership.role, Membership.permissions,
    ).join(Organization, Organization.id == Membership.organization_id).filter(Membership.user_id == user.id)
    return {
        "id": user.id, "name": user.name, "email": user.email,
        "created_at": user.created_at, "email_verified_at": user.email_verified_at,
        "agreements": [{"terms_version": row.terms_version, "dpa_version": row.dpa_version,
                        "accepted_at": row.accepted_at} for row in
                       Acceptance.query.filter_by(user_id=user.id).order_by(Acceptance.id)],
        "login_providers": list(db.session.scalars(db.select(OIDCIdentity.provider).filter_by(user_id=user.id))),
        "memberships": [dict(row._mapping) for row in memberships],
        "contact_requests": [{"created_at": row.created_at, "topic": row.topic, "language": row.language}
                             for row in ContactRequest.query.filter_by(email=user.email)],
    }


_README = {"en": """Joju account export

Keep this archive private. It may contain salaries, bank details and original uploads.
Account/profile.json contains your personal details and memberships.
Companies contains one folder per company you founded, including archived records.
Invitations to other companies do not include their records.
JSON preserves the original data. CSV copies are for spreadsheets and protect formula-like text.
Sales/invoices.json includes invoices and quotes. Match files to records by their numeric IDs.
Recorded and generated payslips are separate. Only active recorded payroll is an expense.
See manifest.json for counts and any PDFs that could not be recreated from saved records.
Passwords, authentication codes, connection secrets and private access links are excluded.
""", "de": """Joju · Kontoexport

Bewahre dieses Archiv sicher auf. Es kann Löhne, Bankdaten und Originaldokumente enthalten.
Account/profile.json enthält dein Profil und deine Firmenzugänge.
Companies enthält für jede von dir gegründete Firma einen Ordner mit den archivierten und aktiven Daten.
Bei Firmen, denen du per Einladung beigetreten bist, bleiben die Firmendaten ausgeschlossen.
JSON enthält die vollständigen Datensätze. CSV eignet sich für Tabellenprogramme.
Sales/invoices.json enthält Rechnungen und Angebote. Die Nummern in den Dateinamen verweisen auf die Datensätze.
Nur aktive, verbuchte Löhne zählen als Aufwand. Generierte Kopien werden separat abgelegt.
manifest.json zeigt die Anzahl Datensätze und meldet PDFs, die sich nicht erstellen liessen.
Passwörter, Anmeldecodes, Zugangsschlüssel und private Freigabelinks sind ausgeschlossen.
""", "fr": """Joju · Export du compte

Protégez cette archive. Elle peut contenir des salaires, des coordonnées bancaires et des originaux.
Account/profile.json contient votre profil et vos accès aux entreprises.
Companies contient les données actives et archivées de chaque entreprise que vous avez fondée.
Les données des entreprises rejointes sur invitation restent exclues.
Les fichiers JSON contiennent les données complètes. Les fichiers CSV sont destinés aux tableurs.
Sales/invoices.json regroupe les factures et les devis. Les identifiants relient les fichiers aux données.
Seuls les salaires comptabilisés et actifs sont des charges. Les copies générées sont classées séparément.
manifest.json indique le nombre de données et signale les PDF qui n’ont pas pu être recréés.
Les mots de passe, codes de connexion, clés d’accès et liens privés sont exclus.
""", "it": """Joju · Esportazione dell’account

Conserva questo archivio al sicuro. Può contenere stipendi, coordinate bancarie e documenti originali.
Account/profile.json contiene il tuo profilo e gli accessi alle aziende.
Companies contiene i dati attivi e archiviati di ogni azienda che hai fondato.
I dati delle aziende a cui hai aderito su invito sono esclusi.
I file JSON contengono tutti i dati. I file CSV sono adatti ai fogli di calcolo.
Sales/invoices.json contiene fatture e preventivi. Gli identificativi collegano i file ai dati.
Solo gli stipendi registrati e attivi sono spese. Le copie generate sono archiviate separatamente.
manifest.json indica il numero di voci e segnala i PDF che non è stato possibile ricreare.
Sono esclusi password, codici di accesso, chiavi di accesso e link privati.
"""}


def _archive(app, user_id, email, auth_version, created_at, workspace_ids):
    # Use a fresh, consistent snapshot for the entire download. Scope document
    # helpers to each verified company without changing the browser session.
    with app.app_context():
        if db.engine.dialect.name == "postgresql":
            db.session.execute(db.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        elif db.engine.dialect.name == "sqlite":
            conn = db.session.connection()
            if not conn.connection.driver_connection.in_transaction:
                conn.exec_driver_sql("BEGIN")
        user = User.query.filter_by(id=user_id, email=email, auth_version=auth_version,
                                    created_at=created_at, disabled_at=None).first_or_404()
        owners = {m.organization_id: m for m in founding_memberships(user_id)}
        if not workspace_ids <= owners.keys():
            abort(403)
        output = _ZipBuffer()
        manifest = {"exported_at": utcnow(), "companies": []}
        with ZipFile(output, mode="w", compression=ZIP_DEFLATED, allowZip64=True) as bundle:
            bundle.writestr("README.txt", _README[request_language()])
            bundle.writestr("Account/profile.json", _json(_profile(user)))
            yield from output.drain()
            for oid in sorted(workspace_ids):
                g.integration_membership = owners[oid]
                summary = yield from _company(bundle, output, owners[oid])
                manifest["companies"].append(summary)
            bundle.writestr("manifest.json", _json(manifest))
        yield from output.drain()


def export_account(user_id, workspace_ids):
    """Return a private streaming download. Browser authentication only."""
    if (not current_user.is_authenticated or current_user.id != user_id or not current_user.email_verified_at
            or g.get("public_demo") or "integration_key_id" in g):
        abort(403)
    ids = frozenset(workspace_ids)
    if not ids <= {m.organization_id for m in founding_memberships(user_id)}:
        abort(403)
    rows = _archive(current_app._get_current_object(), user_id, current_user.email,
                    current_user.auth_version, current_user.created_at, ids)
    return Response(stream_with_context(rows), mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="Joju-{business_today()}.zip"',
        "Cache-Control": "private, no-store", "X-Accel-Buffering": "no",
    })
