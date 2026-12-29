"""Authenticated workspace and editor entry points."""
import uuid
from functools import partial

from babel.numbers import format_currency
from flask import Blueprint, current_app, redirect, render_template, request, session
from flask_login import current_user, login_required
from markupsafe import Markup

from .access import can_access, landing_url, limited, require_write, scoped
from .auth import DEMO_CREDENTIALS, DEMO_INVOICE, reserved_address
from .extensions import limiter
from .finance import PRECISIONS, number
from .i18n import (
    DATE_FORMATS, DEFAULT_DATE_FORMAT, LABELS, LANGUAGES, LOCALES, country_currency,
    request_language, translate,
)
from .models import Invoice
from .regions import visitor_country
from .services import default_taxes, draft_contact, get_invoice, get_profile, ready_quote_count, serialize_invoice
from .validation import combined_rate

bp = Blueprint("pages", __name__)


def icon(name, size=18):
    return Markup('<i data-lucide="{}" width="{}" height="{}" aria-hidden="true"></i>').format(name, size, size)


@bp.app_context_processor
def page_defaults():
    if request.blueprint not in {"auth", "oidc", "pages", "reports", "invitations", "integrations",
                                 "receipts", "projects", "expenses", "payroll", "automations", "assistant",
                                 "receipt_intake", "mcp_oauth", "mailbox", "account", "webhooks", "partner"}:
        return {}
    profile = {}
    if (request.endpoint not in {"pages.free", "integrations.docs", "receipt_intake.guide", "automations.recipes"}
            and not request.endpoint.startswith("invitations.invite")
            and current_user.is_authenticated and not session.get("account_only")):
        profile = get_profile()
    lang = profile.get("language") or request_language()
    return {
        "lang": lang, "profile": profile, "role": profile.get("role"),
        "can": can_access if profile else lambda _: False, "staff": bool(profile) and limited(),
        "workspace_home": landing_url() if profile else "/",
        "tr": partial(translate, lang), "icon": icon, "translations": LABELS.get(lang, {}),
        "currencies": list(PRECISIONS), "date_formats": DATE_FORMATS, "languages": LANGUAGES,
        "brand_colors": ("#086353", "#162f32", "#b53f31", "#d5673f", "#3159dc",
                         "#197392", "#137a71", "#7646ba", "#ac395d"),
        "date_format": profile.get("date_format", DEFAULT_DATE_FORMAT),
        "demo_enabled": current_app.config["DEMO_MODE"],
        "account_enabled": bool(profile and not reserved_address(current_user.email)),
    }


@bp.get("/<any(de,fr,it,en):home_lang>/")
@bp.get("/")
def home(home_lang=None):
    if not current_user.is_authenticated:
        country = visitor_country()
        currency = country_currency(country)
        lang = request_language()
        amount = partial(format_currency, currency=currency, format="#,##0.00",
                         locale=LOCALES[lang] if country == "CH" else lang)
        return render_template("home.html", swiss_market=country == "CH",
                               example_currency=currency, example_amount=amount)
    if current_user.email in DEMO_CREDENTIALS and not limited():
        draft = scoped(Invoice).filter_by(state="draft", number=DEMO_INVOICE).first()
        if draft:
            return redirect(f"/invoices/{draft.id}/edit")
    return redirect(landing_url())


@bp.route("/free", methods=["GET", "POST"])
@limiter.limit("30 per minute", methods=["POST"])
def free():
    """No account, customer catalogue or draft is attached to this workspace."""
    from .guest import initial_document
    from .work_report import work_prefill

    report = work_prefill(request.form, request_language()) if request.method == "POST" else None
    qr_start = request.args.get("qr") == "1"
    invoice = initial_document(request_language(), "CH" if qr_start or report else visitor_country() or "CH")
    invoice["branding"]["swiss_qr"] = qr_start
    return render_template("editor.html", invoice=invoice, qr_start=qr_start,
                           kind="invoice", guest=True, client_id=None, work_report=report)


def workspace(view, **kwargs):
    return render_template(f"manage/{view}.html", **kwargs)


@bp.get("/dashboard")
@login_required
def dashboard():
    return workspace("dashboard", ready_quotes=ready_quote_count())


@bp.get("/invoices")
@bp.get("/quotes")
@login_required
def documents():
    from .mailbox import sharing_options
    return workspace("invoices", kind="quote" if request.path == "/quotes" else "invoice", **sharing_options())


@bp.get("/invoices/<int:invoice_id>")
@login_required
def detail(invoice_id):
    from .mailbox import detail as mail_detail
    doc = get_invoice(invoice_id)
    return workspace("detail", invoice_id=doc.id, kind=doc.kind, **mail_detail(doc))


@bp.get("/customers")
@login_required
def customers():
    return workspace("customers")


@bp.get("/customers/<int:customer_id>")
@login_required
def customer(customer_id):
    from .mailbox import sharing_options
    from .models import Customer
    record = scoped(Customer).filter_by(id=customer_id).first_or_404()
    return workspace("customer", customer_id=customer_id, customer_active=not record.archived, **sharing_options())


@bp.get("/products")
@login_required
def products():
    return workspace("products")


@bp.get("/payments")
@login_required
def payments():
    return workspace("payments")


@bp.get("/settings")
@login_required
def settings():
    from .access import membership

    member = membership()
    first_visit = session.pop("new_workspace", None) == member.organization_id
    if (first_visit or request.args.get("start") == "invoice") and member.role == "owner" and not session.get("demo_token"):
        return workspace("setup")
    return workspace("settings")


@bp.get("/invoices/new")
@bp.get("/quotes/new")
@bp.get("/invoices/<int:invoice_id>/edit")
@login_required
def editor(invoice_id=None):
    from .mailbox import sharing_options
    require_write()
    data = None
    contact_id = None
    kind = "quote" if request.path.startswith("/quotes") else "invoice"
    if invoice_id is not None:
        document = get_invoice(invoice_id)
        if document.state != "draft" or document.filing != "active":
            return redirect(f"/invoices/{invoice_id}")
        data = serialize_invoice(document)
        kind = document.kind
    elif "customer_id" in request.args:
        contact_id = draft_contact(request.args["customer_id"]).id
    taxes = default_taxes()
    return render_template("editor.html", invoice=data, kind=kind, client_id=uuid.uuid4().hex,
                           company_tax=number(combined_rate(taxes)), company_taxes=taxes,
                           initial_customer_id=contact_id, **sharing_options())
