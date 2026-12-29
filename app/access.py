"""All tenant resolution starts from a server-authenticated user."""

from flask import abort, g, request, session
from flask_login import current_user

from .extensions import db
from .models import Membership


MODULES = {
    "receipts": ("Receipts", "Belege", "Justificatifs", "Giustificativi"),
    "projects": ("Projects & time", "Projekte & Zeit", "Projets et temps", "Progetti e ore"),
    "invoices": ("Invoices", "Rechnungen", "Factures", "Fatture"),
    "quotes": ("Quotes", "Angebote", "Devis", "Preventivi"),
    "customers": ("Customers", "Kunden", "Clients", "Clienti"),
    "products": ("Products & services", "Produkte & Leistungen", "Produits et services", "Prodotti e servizi"),
    "payments": ("Payments", "Zahlungen", "Paiements", "Pagamenti"),
    "expenses": ("Expenses", "Ausgaben", "Dépenses", "Spese"),
    "payroll": ("Employees & payroll", "Personal & Löhne", "Personnel et salaires", "Personale e salari"),
    "statistics": ("Statistics", "Statistik", "Statistiques", "Statistiche"),
}


def membership():
    if "integration_membership" in g:
        return g.integration_membership
    if not current_user.is_authenticated:
        abort(401)
    if "membership" not in g:
        query = Membership.query.filter_by(user_id=current_user.id)
        active = session.get("organization_id")
        if active is not None:
            query = query.filter_by(organization_id=active)
        g.membership = query.order_by(Membership.organization_id).first_or_404()
    # A company switch in another tab changes the session for this tab too.
    # The page identity can only veto a request, never select its organization.
    for expected in (request.headers.get("X-Joju-Workspace"), request.args.get("workspace")):
        if expected is not None and expected != str(g.membership.organization_id):
            abort(409, "The active company changed. Reload this page.")
    return g.membership


def org_id():
    return membership().organization_id


def limited():
    member = membership()
    return member.role == "editor" and member.permissions is not None


def can_access(module):
    if g.get("integration_scope") == "assistant":
        return module in MODULES and module in g.get("integration_permissions", ())
    if g.get("integration_scope") == "receipt_upload":
        return module == "receipts"
    if g.get("integration_scope") in {"expenses", "reports"}:
        return module == "expenses" or (module == "statistics" and g.integration_scope == "reports")
    if module == "payroll":
        if not g.get("workspace_payroll_visible", True):
            return False
        member = membership()
        # Legacy staff and bookkeepers never inherit access to salary information.
        return member.role == "owner" or (member.role == "editor" and
            isinstance(member.permissions, list) and "payroll" in member.permissions)
    if not limited():
        return True
    grant = membership().permissions
    return module in MODULES and isinstance(grant, list) and module in grant


def require_payroll():
    require_module("payroll")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        member = membership()
        grant = Membership.query.filter_by(organization_id=member.organization_id, user_id=member.user_id)
        if db.engine.dialect.name == "sqlite":
            grant.update({"role": Membership.role}, synchronize_session=False)
        if grant.populate_existing().with_for_update().first() is None:
            abort(403)
        require_module("payroll")


def require_module(module):
    if not can_access(module):
        abort(403, "You do not have permission for that operation.")


def landing_url():
    if limited():
        from .models import BusinessProfile
        for key in MODULES:
            if not can_access(key):
                continue
            if key == "payroll" and scoped(BusinessProfile).one().details.get("country") != "CH":
                continue
            return "/" + key
        return "/workspaces"
    return "/statistics" if membership().role == "viewer" else "/dashboard"


def authorize_workspace():
    """Check the active company's grants on each authenticated workspace request."""
    group, endpoint = request.blueprint, request.endpoint
    # Public, guest and bearer-token routes authenticate independently. Settings
    # for invitations and API keys already require the administrator role.
    if group not in {"pages", "api", "receipts", "reports", "documents", "projects"}:
        return
    if endpoint in {"pages.free", "pages.home"} or not current_user.is_authenticated:
        return
    if group == "projects" and request.method not in {"GET", "HEAD", "OPTIONS"}:
        require_write()
    if not limited():
        return
    args = request.view_args or {}
    if group in {"receipts", "projects"}:
        return require_module(group)
    if group == "reports":
        return require_module("customers" if endpoint == "reports.export_customers" else "statistics")
    if endpoint in {"api.catalog", "api.restore_catalog", "api.import_catalog"}:
        return require_module(args["kind"] + "s")
    if endpoint == "documents.customer_statement":
        require_module("customers")
        return require_module("invoices")
    if endpoint == "api.payments" or endpoint == "documents.receipt":
        return require_module("payments")
    if endpoint in {"api.bank_preview", "api.bank_confirm", "api.bank_history", "api.bank_detail"}:
        require_module("payments")
        return require_module("invoices")
    if endpoint == "api.tax_rates" and request.method in {"GET", "HEAD"} and can_access("products"):
        return
    if endpoint in {"api.logo_upload", "api.logo_download", "api.tax_rates", "documents.preview"}:
        if can_access("invoices") or can_access("quotes"):
            return  # A preview backed by an ID also passes through get_invoice.
        abort(403)
    if endpoint == "api.invoices":
        return require_module(request.args.get("kind", "invoice") + "s")
    if endpoint == "api.new_invoice":
        from .validation import object_data
        kind = object_data(request.get_json()).get("kind", "invoice")
        return require_module("quotes" if kind == "quote" else "invoices")
    if "invoice_id" in args or endpoint in {"documents.invoice_pdf", "api.download"}:
        from .models import Attachment, Invoice
        doc_id = args.get("invoice_id", args.get("id"))
        if endpoint == "api.download":
            doc_id = owned(Attachment, args["attachment_id"]).invoice_id
        # Draft customer lookup and attachment previews also use the shared
        # invoice URLs. Authorize every operation by the saved document kind.
        kind = scoped(Invoice).with_entities(Invoice.kind).filter_by(id=doc_id).first_or_404()[0]
        require_module(kind + "s")
        if endpoint == "api.add_payment":
            require_module("payments")
        return
    if group == "pages":
        return require_module(request.path.split("/")[1])
    abort(403)


def require_write(*, owner=False):
    allowed = {"owner"} if owner else {"editor", "owner"}
    member = membership()
    if member.role not in allowed:
        abort(403, "You do not have permission for that operation.")
    if owner and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        # Serialize sensitive changes against an administrator's demotion.
        guarded = Membership.query.filter_by(
            user_id=member.user_id, organization_id=member.organization_id, role="owner")
        if db.engine.dialect.name == "sqlite":
            active = guarded.update({"role": Membership.role}, synchronize_session=False)
        else:
            active = guarded.with_for_update().first()
        if not active:
            abort(403)


def scoped(model):
    return model.query.filter_by(organization_id=org_id())


def owned(model, record_id):
    return scoped(model).filter_by(id=record_id).first_or_404()


def audit(action, *, invoice=None, details=None, organization_id=None, public=False):
    from .models import AuditEvent

    if "integration_key_id" in g:
        details = {**(details or {}), "api_key_id": g.integration_key_id}
    db.session.add(AuditEvent(
        organization_id=organization_id if organization_id is not None else org_id(),
        actor_id=None if public or "integration_key_id" in g else current_user.id,
        action=action,
        invoice_id=invoice.id if invoice else None,
        details=details or {},
    ))
