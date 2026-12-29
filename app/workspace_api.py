"""Administrator-authorized API for an entire company, isolated from browser sessions.

Only elected business handlers are exposed. In particular, new browser routes
never become bearer-accessible merely because they were registered.
"""
import re

from flask import Blueprint, abort, current_app, g, jsonify, request

from .public_urls import public_origin
from . import automations, workspace_document_schema
from .access import org_id, require_write, scoped
from .extensions import csrf, db, limiter
from .integrations import authenticate_key, _record_activity
from .models import User
from .validation import object_data

PREFIX = "/api/workspace/v1"
# Reuse validators, immutable-document transitions, audit events and locks.
# Never include auth, invitations, mailbox connections, OAuth, key management,
# platform admin, workspace switching or any HTML form.
HANDLERS = {
    "credit_notes": "listing preview issue pdf refund",
    "workspace_delivery": "send_invoice hooks hook rotate test history replay bounce",
    "api": """profile tax_rates catalog import_catalog restore_catalog draft_customer draft_customer_search
        payments invoices new_invoice single_invoice file_document issue quote_decision duplicate
        revise cancel add_payment correct_payment mark_sent share reminders reminder_pdf signed_quote
        logo_upload logo_download attachments download bank_preview bank_confirm bank_history
        bank_detail email_senders deliver delivery_preview email_deliveries email_draft reminder_draft followup""",
    "documents": "preview invoice_pdf customer_statement receipt",
    "receipts": "listing upload find_date edit delete_receipt original preview export export_count",
    "projects": "project_list save_project timesheet save_entry start stop draft export",
    "expenses": "listing schedules receipt_choices receipt_upload original create change",
    "payroll": """overview employee history delete_slip calculate_document generate_document generated_pdf
        generated_inputs preview confirm void pdf export pay_delivery""",
    "reports": "export_customers export_business export",
}
UPLOADS = {"api.bank_preview", "api.bank_confirm", "api.logo_upload", "api.attachments",
           "receipts.upload", "expenses.receipt_upload"}
EMAIL_WRITES = {"workspace_delivery.send_invoice", "api.deliver", "api.delivery_preview", "api.email_draft", "api.reminder_draft",
                "payroll.pay_delivery"}
FORMATS = {"reports.export_business": ("xlsx", "pdf"), "reports.export": ("csv", "zip"),
           "receipts.export": ("xlsx", "zip")}


def _schedules():
    def present(row):
        return dict(source=row.source_id, next_date=row.next_date.isoformat(), enabled=row.enabled,
                    months=row.months, auto_issue=row.auto_issue, version=row.version)

    if request.method in ("GET", "HEAD"):
        return jsonify([present(row) for row in scoped(automations.InvoiceSchedule)])
    data = object_data(request.get_json()).copy()
    if set(data) - {"source", "version", "action", "first", "months", "auto_issue"}:
        abort(422, "Unknown schedule field.")
    if type(data.get("auto_issue", False)) is not bool:
        abort(422, "auto_issue must be a boolean.")
    data["auto_issue"] = "on" if data.get("auto_issue") else ""
    return jsonify(present(automations.configure_schedule(data)))


def _proxy(endpoint):
    # endpoint comes solely from HANDLERS at startup. Never dispatch a user URL.
    group = endpoint.split(".")[0]

    def invoke(**kwargs):
        for check in current_app.before_request_funcs.get(group, ()):
            response = check()
            if response is not None:
                return response
        return current_app.view_functions[endpoint](**kwargs)
    return invoke


def _authorize():
    key = authenticate_key(scope="workspace")
    # No login_user, cookie writes, implicit browser membership or platform-admin privileges.
    g._login_user = db.session.get(User, key.created_by)
    g.workspace_api_key = key
    for expected in (request.headers.get("X-Joju-Workspace"), request.args.get("workspace")):
        if expected is not None and expected != str(org_id()):
            abort(409, "Workspace mismatch.")
    require_write(owner=True)
    origin = current_app.extensions["workspace_api"][request.endpoint]
    # Reports and expenses use the same payroll visibility check as the UI.
    # A single payslip action must not grant company-wide salary aggregates.
    if key.scope == "custom":
        g.workspace_payroll_visible = origin.startswith("payroll.") or "get_payroll" in key.permissions
    if origin in UPLOADS and request.method == "POST":
        request.max_content_length = (16 if origin == "api.attachments" else 13) * 1024 * 1024
    if origin in EMAIL_WRITES:
        request.max_content_length = 65536


def _finish(response):
    key = g.get("workspace_api_key")
    if key is not None and 200 <= response.status_code < 300:
        _record_activity(key, request.method + " " + request.url_rule.rule)
        db.session.commit()
    return response


def register(app):
    bp = Blueprint("workspace_api", __name__, url_prefix=PREFIX)
    bp.before_request(_authorize)
    bp.after_request(_finish)
    csrf.exempt(bp)
    limiter.limit("90 per minute")(bp)
    origins = app.extensions["workspace_api"] = {"workspace_api.schedules": "workspace.schedules"}
    bp.add_url_rule("/schedules", "schedules", _schedules, methods=["GET", "POST"])
    allowed = {group + "." + name for group, names in HANDLERS.items() for name in names.split()}
    for rule in list(app.url_map.iter_rules()):
        if rule.endpoint not in allowed:
            continue
        path = rule.rule.removeprefix("/api")
        name = "business_" + str(len(origins))
        origins["workspace_api." + name] = rule.endpoint
        methods = rule.methods - {"OPTIONS", "HEAD"}
        view = _proxy(rule.endpoint)
        if rule.endpoint in EMAIL_WRITES:
            view = limiter.limit("8 per minute", methods=["POST"])(view)
        bp.add_url_rule(path, name, view, methods=methods, defaults=rule.defaults)
    app.register_blueprint(bp)
    app.add_url_rule("/api-docs/workspace.json", "workspace_contract", contract)


def contract():
    return jsonify(workspace_spec())


def workspace_spec():
    from .api_permissions import describe_permissions

    # The route table is fixed at startup. Cache the public schema per app
    # and build a fresh response for each request.
    if current_app.extensions.get("workspace_spec_origin") != public_origin():
        current_app.extensions["workspace_spec"] = describe_permissions(_workspace_spec(), workspace=True)
        current_app.extensions["workspace_spec_origin"] = public_origin()
    return current_app.extensions["workspace_spec"]


def _workspace_spec():
    from . import extended_schema, workspace_credit_schema
    from . import workspace_catalog_schema as catalog
    from . import workspace_operations_schema as operations
    from . import workspace_payroll_schema as compensation
    from .workspace_contract import ERRORS, ID, finish, success

    schemas = {**workspace_document_schema.schemas(), **catalog.schemas(), **operations.schemas(),
               **compensation.schemas(), **workspace_credit_schema.schemas()}
    # The CAMT handlers and file formats are shared with the invoice API. Keep the
    # workspace URL, route parameters, operation IDs and authentication separate.
    bank = {"components": {"schemas": schemas}, "paths": {}}
    extended_schema._bank(bank)
    paths = {}
    for rule in current_app.url_map.iter_rules():
        endpoint = current_app.extensions["workspace_api"].get(rule.endpoint)
        if not endpoint:
            continue
        group, action = endpoint.split(".")
        for extension in FORMATS.get(endpoint, ("",)):
            path = rule.rule.removeprefix(PREFIX).replace("<extension>", extension)
            path = re.sub(r"<int:(\w+)>", r"{\1}", path)
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                op = {
                    "operationId": method.lower() + "_" + re.sub(r"\W+", "_", path).strip("_"),
                    "tags": [path.split("/")[1]],
                    "parameters": [
                        {"in": "path", "name": name, "required": True, "schema": ID}
                        for name in re.findall(r"{(\w+)}", path)],
                }
                if endpoint == "workspace.schedules":
                    catalog.schedules(op, method)
                elif endpoint in {"api.catalog", "api.import_catalog", "api.restore_catalog", "api.profile", "api.tax_rates",
                                  "api.logo_upload", "api.logo_download", "api.draft_customer", "api.draft_customer_search"}:
                    catalog.catalog(op, endpoint, method, path)
                elif endpoint.startswith("api.bank_"):
                    _bank_operation(op, bank, path, method)
                elif group == "credit_notes":
                    workspace_credit_schema.describe(op, endpoint, method, path)
                elif group == "receipts" or endpoint in {"expenses.original", "expenses.receipt_upload"}:
                    operations.receipts(op, action, path)
                elif group == "expenses":
                    operations.expenses(op, action, method)
                elif group == "projects":
                    operations.projects(op, action, method)
                elif group == "reports":
                    operations.reports(op, action, path)
                elif group == "payroll" and action != "pay_delivery":
                    compensation.payroll(op, action, method)
                else:
                    workspace_document_schema.describe(op, endpoint, method, path)
                catalog.synchronization(op, method, path)
                finish(op)
                paths.setdefault(path, {})[method.lower()] = op
    return {
        "openapi": "3.1.0",
        "info": {"title": "Joju workspace API", "version": "1.1.0",
                 "description": "Administrator-issued custom or full workspace keys. Operations run immediately. "
                 "For custom access grant only the x-permission operations required. "
                 "Custom keys need get_payroll for salary totals in expenses and reports. "
                 "Use the current version for edits. See /api-docs#workspace for examples."},
        "servers": [{"url": public_origin() + PREFIX}],
        "tags": [{"name": "email", "description": "Company mailbox delivery, submission history and email drafts.",
                  "externalDocs": {"description": "Preview and send an invoice", "url": public_origin() + "/api-docs/delivery.md"}}],
        "security": [{"workspaceKey": []}],
        "components": {"securitySchemes": {"workspaceKey": {"type": "http", "scheme": "bearer",
                       "description": "Use an expiring custom key with the indicated operation grants or an existing full workspace key."}},
                       "responses": {"Failure" + code: success(message, "Error", {"error": message})
                                     for code, message in ERRORS.items()},
                       "schemas": schemas},
        "paths": paths,
    }


def _bank_operation(op, bank, path, method):
    from .workspace_contract import DAY_1, JSON, STAMP

    origin = bank["paths"]["/api/v1" + path.replace("{import_id}", "{id}")][method.lower()]
    op.update(summary=origin["summary"], description=origin["description"])
    op["parameters"].extend(p for p in origin["parameters"] if p["in"] != "path")
    row = dict(index=0, date=DAY_1, amount="240.00", currency="CHF", payer="", description="", reference="0142",
               reversal=False, status="matched", invoice_id=142, suggested_id=142, number="0142", customer="Alpine AG",
               balance="240.00", applied="240.00", remaining="0.00", excess="0.00", selected=True)
    base = dict(kind="camt.053", account="CH •••• 1234", currency="CHF", skipped=0)
    record = dict(base, id=1, count=1, applied_count=1, created_at=STAMP)
    example = [record] if path == "/bank-imports" else dict(record, rows=[row])
    if "requestBody" in origin:
        op["requestBody"] = origin["requestBody"]
        form = {"file": "entries.xml", "choices": "{}"}
        if path.endswith("/preview"):
            example = dict(base, token="example-review-token", rows=[row], invoices=[dict(
                id=142, number="0142", customer="Alpine AG", currency="CHF", balance="240.00")])
        else:
            form["token"] = "replace-with-preview-token"
        op["requestBody"]["content"]["multipart/form-data"]["example"] = form
    op["responses"] = {k: v for k, v in origin["responses"].items() if k.startswith("2")}
    for response in op["responses"].values():
        response["content"][JSON]["example"] = example
