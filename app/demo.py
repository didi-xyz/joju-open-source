"""Short-lived sample companies. Never log a public visitor into the development seed."""

import hashlib
import secrets
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

import click
from flask import Blueprint, abort, g, redirect, request, session
from flask_login import current_user, login_user, logout_user
from flask_wtf.csrf import generate_csrf
from PIL import Image, ImageDraw, ImageFont

from .access import audit, scoped
from .extensions import db, limiter
from .expenses import Expense
from .payroll import Employee, GeneratedPayslip, Payslip
from .i18n import business_today, request_language, translate
from .models import (
    Attachment, AuditEvent, BusinessProfile, Customer, DocumentTemplate, Invoice,
    InvoiceItem, InvoiceReminder, InvoiceRevision, InvoiceSequence, Membership, Organization, Payment,
    Product, Receipt, TaxRate, User, utcnow, CreditNote, Refund,
)
from .projects import Project, TimeEntry
from .services import apply_document, catalog_record, create_draft, default_data, new_business, record_issuance
from .validation import CUSTOMER, SWISS_STYLE

bp = Blueprint("demo", __name__)
LIFETIME = timedelta(minutes=30)
DEMO_DOMAIN = "@demo.joju.invalid"
# SIX Style Guide QR-bill, sample payment part (p. 12). Only for disposable trials.
DEMO_QR_IBAN = "CH44 3199 9123 0008 8901 2"


class DemoSession(db.Model):
    __tablename__ = "demo_sessions"
    organization_id = db.Column(db.ForeignKey("organizations.id"), primary_key=True)
    user_id = db.Column(db.ForeignKey("users.id"), unique=True, nullable=False)
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _remove(workspaces):
    """Remove only explicitly marked tenants. An unexpected foreign key fails closed."""
    if not workspaces:
        return
    oids = [row.organization_id for row in workspaces]
    uids = [row.user_id for row in workspaces]
    for model in (
        GeneratedPayslip, Payslip, Employee, Expense,
        TimeEntry, Project, Attachment, Receipt, AuditEvent, Payment, InvoiceRevision, InvoiceReminder,
        CreditNote, Refund, InvoiceItem, Invoice, Product, Customer, TaxRate, InvoiceSequence,
        DocumentTemplate, BusinessProfile, Membership, DemoSession,
    ):
        model.query.filter(model.organization_id.in_(oids)).delete(synchronize_session=False)
    Organization.query.filter(Organization.id.in_(oids)).delete(synchronize_session=False)
    User.query.filter(User.id.in_(uids), User.email.endswith(DEMO_DOMAIN)).delete(synchronize_session=False)
    db.session.commit()


def _workspaces():
    return DemoSession.query.join(User).filter(User.email.endswith(DEMO_DOMAIN))


def purge_expired():
    rows = (_workspaces().filter(DemoSession.expires_at <= utcnow())
            .order_by(DemoSession.expires_at).limit(20)
            .with_for_update(skip_locked=True, of=DemoSession).all())
    _remove(rows)
    return len(rows)


@bp.cli.command("purge")
def purge():
    """Delete expired demos without waiting for a new visitor."""
    total = 0
    while count := purge_expired():
        total += count
    click.echo(f"Removed {total} expired demo workspaces.")


def load_demo_user(user_id):
    # A signed session also needs a live, matching server-side token. Reusing
    # an ID after deletion must never reopen a different visitor's workspace.
    token = session.get("demo_token")
    if not isinstance(token, str) or len(token) != 43:
        session.clear()
        return None
    row = _workspaces().filter(
        DemoSession.organization_id == session.get("organization_id"),
        DemoSession.token_hash == _digest(token),
        DemoSession.expires_at > utcnow(),
    ).first()
    if row and str(row.user_id) == str(user_id):
        member = db.session.get(Membership, (row.user_id, row.organization_id))
        if member and member.role == "owner":
            g.membership = member
            return db.session.get(User, row.user_id)
    session.clear()
    return None


# New privileged routes must be explicitly reviewed before a demo can use them.
# No email, public links, credentials, invitations, uploads or paid OCR.
_WRITES = {
    "credit_notes.issue", "credit_notes.preview", "credit_notes.refund",
    "automations.save_rules", "automations.prepare", "automations.schedule",
    "automations.approve", "automations.dismiss",
    "api.file_document", "expenses.create", "expenses.change",
    "payroll.employee", "payroll.preview", "payroll.confirm", "payroll.void",
    "payroll.generate_document", "payroll.calculate_document", "payroll.email_draft", "payroll.delete_slip",
    "api.profile", "api.tax_rates", "api.catalog", "api.restore_catalog", "api.draft_customer", "api.draft_customer_search",
    "api.new_invoice", "api.single_invoice", "api.issue", "api.duplicate", "api.revise", "api.cancel",
    "api.quote_decision",
    "api.add_payment", "api.correct_payment", "api.reminders", "api.email_draft", "api.reminder_draft", "documents.preview",
    "projects.save_project", "projects.save_entry",
    "projects.start", "projects.stop", "projects.draft", "receipts.edit", "receipts.delete_receipt",
}
_READS = {"pages", "api", "reports", "documents", "projects", "receipts", "expenses", "payroll", "automations", "credit_notes"}


@bp.app_context_processor
def demo_context():
    return {"public_demo": g.get("public_demo", False)}


@bp.before_app_request
def restrict_demo():
    if not session.get("demo_token") or request.blueprint in {"guest", "discovery"} or request.endpoint in {
        "health", "static", "pages.free", "integrations.docs",
    }:
        return
    if not current_user.is_authenticated:
        return
    g.public_demo = True
    if request.endpoint == "auth.logout" and request.method == "POST":
        return leave()
    if request.blueprint == "demo" or request.endpoint == "chat.ask":  # Read-only, stays in this workspace.
        return
    if request.method in {"GET", "HEAD"} and request.blueprint in _READS:
        return
    if request.endpoint in _WRITES:
        request.max_content_length = 64 * 1024
        if request.endpoint != "documents.preview":
            with limiter.shared_limit("200 per hour", scope="demo-writes",
                                      key_func=lambda: str(g.membership.organization_id)):
                pass
        return
    abort(403, translate(request_language(),
        "Create an account to use this feature.", "Erstelle ein Konto, um diese Funktion zu nutzen.",
        "Créez un compte pour utiliser cette fonction.", "Crea un account per usare questa funzione."))


@bp.post("/demo/leave")
def leave():
    if not session.get("demo_token") or not current_user.is_authenticated:
        return redirect("/")
    row = _workspaces().filter(
        DemoSession.user_id == current_user.id, DemoSession.organization_id == g.membership.organization_id,
        DemoSession.token_hash == _digest(session["demo_token"])
    ).with_for_update(of=DemoSession).first()
    logout_user()
    session.clear()
    if row:
        _remove([row])
    page = "/register" if request.form.get("register") else "/"
    return redirect(f"{page}?lang={request_language()}", code=303)


@bp.post("/demo")
@limiter.limit("8 per hour")
@limiter.limit("180 per hour", key_func=lambda: "all-demos")
def start():
    if current_user.is_authenticated:
        return redirect("/")
    purge_expired()
    language = request_language()
    # The random address cannot receive mail or sign in via a provider. These
    # visitors have no password and never acquire verified account status.
    user, oid = new_business("Alex Meyer", "Alp Studio", secrets.token_hex(16) + DEMO_DOMAIN,
                             None, language=language, password_hash="", branding={**SWISS_STYLE, "swiss_qr": True})
    user.email_verified_at = None
    session.clear()
    g.pop("csrf_token", None)
    generate_csrf()
    login_user(user)
    token = secrets.token_urlsafe(32)
    session.update(organization_id=oid, demo_token=token)
    db.session.add(DemoSession(organization_id=oid, user_id=user.id, token_hash=_digest(token),
                               expires_at=utcnow() + LIFETIME))
    _sample_data(oid, user.id, language)
    db.session.commit()
    return redirect("/dashboard", code=303)


def _sample_data(oid, uid, language):
    def tr(*args):
        return translate(language, *args)

    today = business_today()
    profile = scoped(BusinessProfile).one()
    profile.details = {**profile.details, "iban": DEMO_QR_IBAN, "address": "Limmatstrasse 42", "postal_code": "8005",
                       "city": "Zürich", "email": "hello@alp-studio.test", "logo": "/static/forma.png"}
    clients = [Customer(organization_id=oid, **{**CUSTOMER, "name": name, "city": city,
               "postal_code": code, "email": f"info@client-{code}.test", "address": street})
               for name, city, code, street in (
                   ("Atelier Bern AG", "Bern", "3011", "Kramgasse 9"),
                   ("Alpine Labs", "Lugano", "6900", "Via Nassa 14"),
                   ("Studio Léman", "Lausanne", "1003", "Rue de Bourg 7"),
               )]
    vat = Decimal("8.1")
    db.session.add(TaxRate(organization_id=oid, name=tr("VAT", "MWST", "TVA", "IVA"),
                           rate=vat, is_default=True))
    products = [Product(organization_id=oid, name=name, price=price, unit="h",
                        description="", tax=None) for name, price in (
        (tr("Consulting", "Beratung", "Conseil", "Consulenza"), 140),
        (tr("Design", "Gestaltung", "Design", "Design"), 120),
        (tr("Photography", "Fotografie", "Photographie", "Fotografia"), 160),
    )]
    project = Project(organization_id=oid, name="Atelier Bern · Website",
                      customer=clients[0].name, budget_minutes=1200)
    db.session.add_all([*clients, *products, project])
    db.session.flush()
    db.session.add(TimeEntry(organization_id=oid, project_id=project.id, user_id=uid, day=today,
                             seconds=5400, description=products[1].name))
    for kind, age, index, hours, state in (
        ("invoice", 39, 1, 6, "issued"), ("invoice", 7, 2, 5, "issued"),
        ("invoice", 3, 0, 9, "paid"), ("invoice", 0, 0, 3, "draft"),
        ("quote", 0, 2, 12, "draft"), ("quote", 4, 1, 8, "accepted"),
    ):
        invoice = create_draft(kind)
        day = today - timedelta(days=age)
        product = products[index]
        apply_document(invoice, {
            **default_data(kind), "issue_date": day.isoformat(),
            "due_date": (day + timedelta(days=30)).isoformat(),
            "customer": catalog_record(clients[index]),
            "items": [{**catalog_record(product), "product_id": product.id, "quantity": str(hours)}],
        })
        if state != "draft":
            record_issuance(invoice)
        if state == "accepted":
            invoice.delivery_status = "sent"
            audit("marked_sent", invoice=invoice)
            invoice.options = {**invoice.options, "quote_decision": "accepted"}
            audit("quote_accepted", invoice=invoice)
        if state == "paid":
            invoice.paid = invoice.total
            db.session.add(Payment(organization_id=oid, invoice=invoice, date=today, amount=invoice.paid,
                                   method=tr("Bank transfer", "Überweisung", "Virement", "Bonifico"),
                                   reference=invoice.number))
            audit("payment", invoice=invoice)
    _sample_receipt(oid, uid, today)
    _sample_costs(oid, uid, today, language)


def _sample_costs(oid, uid, today, language):
    from .salary import calculate

    def tr(*words):
        return translate(language, *words)

    previous = today.replace(day=1) - timedelta(days=1)
    db.session.add(Expense(
        organization_id=oid, label=tr("Studio rent", "Studiomiete", "Loyer du studio", "Affitto studio"),
        category="premises", amount=Decimal("850"), vat=Decimal(0), currency="CHF",
        start_date=previous.replace(day=1), anchor_day=1, frequency="monthly"))
    common = dict(address="Musterweg 5\n8001 Zürich", language=language, start_date="", end_date="",
                  withholding="0.00", accident_rate="1.15", sickness_rate="0.5", employer_rate="2.3")
    anna = Employee(organization_id=oid, number="0047", details=dict(
        common, name="Anna Muster", email="anna@example.test", job=tr("Designer", "Grafikerin", "Graphiste", "Grafica"),
        salary="5600.00", pension="200.00", employer_pension="300.00", pay_type="monthly"))
    hourly = Employee(organization_id=oid, number="0048", details=dict(
        common, name="Luca Rossi", email="luca@example.test", job=tr("Photographer", "Fotograf", "Photographe", "Fotografo"),
        pay_type="hourly", hourly_rate="40.00", hours="80", salary="0.00", pension="120.00", employer_pension="150.00",
        thirteenth=True, reimbursement="45.00"))
    db.session.add_all([anna, hourly])
    db.session.flush()
    if previous.year in (2026, 2027):
        person = {**anna.details, "id": anna.id, "number": anna.number, "version": 1, "archived": False}
        pay = calculate(person, previous, {}, [], language)
        company = {k: value for k, value in scoped(BusinessProfile).one().details.items()
                   if k in ("name", "address", "postal_code", "city", "email", "registration")}
        db.session.add(Payslip(
            organization_id=oid, employee_id=anna.id, created_by=uid, period_end=previous,
            revision=1, cost=Decimal(pay["cost"]),
            snapshot={"employee": person, "company": company, "revision": 1, "pay": pay}))


def _sample_receipt(oid, uid, day):
    image = Image.new("RGB", (450, 365), "white")
    draw = ImageDraw.Draw(image)
    draw.multiline_text((38, 34), f"Papeterie Alpina\n8005 Zürich\n\n{day:%d.%m.%Y}\n"
                        "A4 · 500\n________________________\nTotal        CHF 12.90\n\nDEMO",
                        fill="#183b34", font=ImageFont.load_default(size=24), spacing=10)
    data = BytesIO()
    image.save(data, "PNG")
    content = data.getvalue()
    db.session.add(Receipt(organization_id=oid, uploaded_by=uid, filename="Papeterie.png",
                           mime="image/png", content=content, digest=hashlib.sha256(content).hexdigest(),
                           pages=1, merchant="Papeterie Alpina", day=day, period=day.strftime("%Y-%m"),
                           amount=Decimal("12.90"), currency="CHF", category="office", source="manual"))
