"""Tenant-owned records, immutable document snapshots and append-only events."""

from datetime import datetime, timezone
from decimal import Decimal

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlalchemy.types import BigInteger, Numeric, TypeDecorator
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db


def utcnow():
    return datetime.now(timezone.utc)


def utc_timestamp(value):
    """SQLite drops stored UTC offsets. PostgreSQL can return any session offset."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class ExactDecimal(TypeDecorator):
    """PostgreSQL NUMERIC. SQLite dev/test uses scaled integers, never REAL."""

    impl = Numeric
    cache_ok = True

    def __init__(self, scale=2):
        self.scale = scale
        super().__init__(18, scale)

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(BigInteger())
        return dialect.type_descriptor(self.impl)

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        value = Decimal(value)
        scaled = value.scaleb(self.scale)
        if scaled != scaled.to_integral_value() or abs(scaled) >= 10 ** 18:
            raise ValueError("Invalid numeric scale or size")
        return int(scaled) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        if value is None or dialect.name != "sqlite":
            return value
        return Decimal(value).scaleb(-self.scale)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    email = db.Column(db.String(254), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    email_verified_at = db.Column(db.DateTime(timezone=True))
    disabled_at = db.Column(db.DateTime(timezone=True))
    auth_changed_at = db.Column(db.DateTime(timezone=True))
    auth_version = db.Column(db.Integer, default=0, server_default="0", nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method="scrypt")

    def check_password(self, password):
        return bool(self.password_hash) and check_password_hash(self.password_hash, password)

    @property
    def is_active(self):
        return self.disabled_at is None


class AdminOwner(db.Model):
    """A singleton credential, never a role on a customer account."""
    __tablename__ = "admin_owner"
    id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    owner_digest = db.Column(db.String(64), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    encrypted_totp = db.Column(db.String(256), nullable=False)
    last_step = db.Column(db.BigInteger, nullable=False)
    recovery_digests = db.Column(db.JSON, nullable=False)
    version = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    session_digest = db.Column(db.String(64))
    session_started = db.Column(db.DateTime(timezone=True))
    last_seen = db.Column(db.DateTime(timezone=True))
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)
    __mapper_args__ = {"version_id_col": version}


class AdminSetup(db.Model):
    __tablename__ = "admin_setups"
    id = db.Column(db.String(64), primary_key=True)
    owner_digest = db.Column(db.String(64), nullable=False)
    code_digest = db.Column(db.String(64))
    encrypted_totp = db.Column(db.String(256))
    recovery_version = db.Column(db.Integer)
    attempts = db.Column(db.Integer, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)


class AdminEvent(db.Model):
    __tablename__ = "admin_events"
    id = db.Column(db.Integer, primary_key=True)
    action = db.Column(db.String(40), nullable=False)
    user_id = db.Column(db.Integer, index=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    details = db.Column(db.JSON, nullable=False, default=dict)


class OIDCIdentity(db.Model):
    __tablename__ = "oidc_identities"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    provider = db.Column(db.String(16), nullable=False)
    issuer = db.Column(db.String(255), nullable=False)
    subject = db.Column(db.String(255), nullable=False)
    __table_args__ = (UniqueConstraint("provider", "issuer", "subject"),
                      UniqueConstraint("user_id", "provider"))


class EmailChallenge(db.Model):
    __tablename__ = "email_challenges"
    id = db.Column(db.String(64), primary_key=True)
    email = db.Column(db.String(254), nullable=False, index=True)
    code_digest = db.Column(db.String(64), nullable=False)
    payload = db.Column(db.JSON, nullable=False)
    attempts = db.Column(db.Integer, nullable=False)
    sent_at = db.Column(db.DateTime(timezone=True), nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)


class Organization(db.Model):
    __tablename__ = "organizations"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    receipt_ai = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class Membership(db.Model):
    __tablename__ = "memberships"
    user_id = db.Column(db.ForeignKey("users.id"), primary_key=True)
    organization_id = db.Column(db.ForeignKey("organizations.id"), primary_key=True, index=True)
    role = db.Column(db.String(16), nullable=False)
    # NULL preserves the previous all-module editor role. New staff grants
    # always carry an explicit list. An empty list grants no modules.
    permissions = db.Column(db.JSON(none_as_null=True))
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'editor', 'viewer')", name="valid_role"),
    )


class TenantRecord:
    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(db.ForeignKey("organizations.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class Receipt(TenantRecord, db.Model):
    """Original purchase evidence. Month-only filing never invents a day."""
    __tablename__ = "receipts"
    uploaded_by = db.Column(db.ForeignKey("users.id"), nullable=False)
    via_expense = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    filename = db.Column(db.String(220), nullable=False)
    mime = db.Column(db.String(40), nullable=False)
    content = db.deferred(db.Column(db.LargeBinary, nullable=False))
    digest = db.Column(db.String(64), nullable=False)
    pages = db.Column(db.Integer, nullable=False)
    merchant = db.Column(db.String(160), nullable=False, default="")
    day = db.Column(db.Date)
    period = db.Column(db.String(7))
    currency = db.Column(db.String(3), nullable=False, default="")
    amount = db.Column(ExactDecimal(3))
    vat = db.Column(ExactDecimal(3))
    category = db.Column(db.String(32), nullable=False, default="other")
    source = db.Column(db.String(16), nullable=False)
    note = db.Column(db.String(1000), nullable=False, default="")
    archived = db.Column(db.Boolean, nullable=False, default=False)
    version = db.Column(db.Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        UniqueConstraint("organization_id", "digest"),
        Index(None, "organization_id", "archived", "period", "day"),
    )


class BusinessProfile(TenantRecord, db.Model):
    __tablename__ = "business_profiles"
    details = db.Column(db.JSON, nullable=False)
    __table_args__ = (UniqueConstraint("organization_id"),)


class DocumentTemplate(TenantRecord, db.Model):
    __tablename__ = "document_templates"
    settings = db.Column(db.JSON, nullable=False)
    __table_args__ = (UniqueConstraint("organization_id"),)


class TaxRate(TenantRecord, db.Model):
    __tablename__ = "tax_rates"
    name = db.Column(db.String(100), nullable=False)
    rate = db.Column(ExactDecimal(3), nullable=False)
    is_default = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    __table_args__ = (UniqueConstraint("organization_id", "rate", "name"),)


class InvoiceSequence(TenantRecord, db.Model):
    __tablename__ = "invoice_sequences"
    kind = db.Column(db.String(12), nullable=False)
    value = db.Column(db.Integer, nullable=False, default=0)
    __table_args__ = (UniqueConstraint("organization_id", "kind"),)


class Customer(TenantRecord, db.Model):
    external_id = db.Column(db.String(128))
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    __tablename__ = "customers"
    name = db.Column(db.String(160), nullable=False)
    contact = db.Column(db.String(160), nullable=False)
    email = db.Column(db.String(254), nullable=False)
    phone = db.Column(db.String(60), nullable=False)
    address = db.Column(db.String(500), nullable=False)
    postal_code = db.Column(db.String(24), nullable=False)
    city = db.Column(db.String(140), nullable=False)
    country = db.Column(db.String(2), nullable=False)
    tax_id = db.Column(db.String(100), nullable=False)
    terms = db.Column(db.Integer, nullable=False)
    currency = db.Column(db.String(3), nullable=False)
    archived = db.Column(db.Boolean, nullable=False, default=False)
    __table_args__ = (Index(None, "organization_id", "name"),
                      Index("ix_customers_org_updated", "organization_id", "updated_at"),
                      Index("uq_customers_org_external_id", "organization_id", "external_id", unique=True),)


class Product(TenantRecord, db.Model):
    external_id = db.Column(db.String(128))
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    sku = db.Column(db.String(128))
    __tablename__ = "products"
    name = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=False)
    unit = db.Column(db.String(40), nullable=False)
    price = db.Column(ExactDecimal(4), nullable=False)
    # The scalar keeps existing overrides. Named selections carry their own rates.
    tax = db.Column(ExactDecimal(3))
    taxes = db.Column(db.JSON(none_as_null=True))
    archived = db.Column(db.Boolean, nullable=False, default=False)
    __table_args__ = (Index(None, "organization_id", "name"),
                      Index("ix_products_org_updated", "organization_id", "updated_at"),
                      Index("uq_products_org_external_id", "organization_id", "external_id", unique=True),
                      Index("uq_products_org_sku", "organization_id", "sku", unique=True),)


class Invoice(TenantRecord, db.Model):
    __tablename__ = "invoices"
    kind = db.Column(db.String(12), nullable=False)
    number = db.Column(db.String(48), nullable=False)
    client_id = db.Column(db.String(64))
    version = db.Column(db.Integer, nullable=False, default=1)
    state = db.Column(db.String(12), nullable=False, default="draft")
    filing = db.Column(db.String(10), nullable=False, default="active", server_default="active")
    delivery_status = db.Column(db.String(12), nullable=False, default="unsent")
    customer_id = db.Column(db.ForeignKey("customers.id"))
    customer = db.Column(db.JSON)
    business = db.Column(db.JSON, nullable=False)
    branding = db.Column(db.JSON, nullable=False)
    issue_date = db.Column(db.Date, nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    currency = db.Column(db.String(3), nullable=False)
    discount = db.Column(ExactDecimal(3), nullable=False)
    shipping = db.Column(ExactDecimal(3), nullable=False)
    total = db.Column(ExactDecimal(3), nullable=False)
    paid = db.Column(ExactDecimal(3), nullable=False, default=Decimal("0"))
    # Preserve the original billed amount and principal payments separately.
    reminder_count = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    reminder_fees = db.Column(ExactDecimal(3), nullable=False, default=Decimal("0"), server_default="0")
    fees_paid = db.Column(ExactDecimal(3), nullable=False, default=Decimal("0"), server_default="0")
    # Paid and fees_paid are net cash. The immutable original and individual
    # payment records remain unchanged when we credit a sale or refund cash.
    credited = db.Column(ExactDecimal(3), nullable=False, default=Decimal("0"), server_default="0")
    refunded = db.Column(ExactDecimal(3), nullable=False, default=Decimal("0"), server_default="0")
    options = db.Column(db.JSON, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    items = db.relationship("InvoiceItem", order_by="InvoiceItem.position", cascade="all, delete-orphan")
    payments = db.relationship("Payment", order_by="Payment.id", back_populates="invoice")
    attachments = db.relationship("Attachment", order_by="Attachment.id")
    history = db.relationship("AuditEvent", order_by="AuditEvent.id.desc()")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        UniqueConstraint("organization_id", "kind", "number"),
        UniqueConstraint("organization_id", "client_id"),
        Index(None, "organization_id", "kind", "issue_date"),
        Index(None, "organization_id", "customer_id"),
        Index(None, "organization_id", "state", "due_date"),
        CheckConstraint("state IN ('draft', 'issued', 'cancelled')", name="valid_state"),
        CheckConstraint("filing IN ('active', 'archived', 'trash')", name="valid_filing"),
        CheckConstraint("kind IN ('invoice', 'quote')", name="valid_kind"),
        CheckConstraint("paid >= 0 AND paid <= total", name="paid_in_range"),
        {"sqlite_autoincrement": True},
    )

    @property
    def total_due(self):
        return self.total + (self.reminder_fees or Decimal(0)) - (self.credited or Decimal(0))

    @property
    def received(self):
        return self.paid + (self.fees_paid or Decimal(0))

    @property
    def balance(self):
        return max(Decimal(0), self.total_due - self.received)

    @property
    def refundable(self):
        return max(Decimal(0), self.received - self.total_due)


class Adjustment(TenantRecord):
    """Immutable facts and response snapshots for repeatable API retries."""
    invoice_id = db.Column(db.ForeignKey("invoices.id"), nullable=False)
    date = db.Column(db.Date, nullable=False)
    amount = db.Column(ExactDecimal(3), nullable=False)
    version = db.Column(db.Integer, nullable=False)
    refundable = db.Column(ExactDecimal(3), nullable=False)
    request_hash = db.Column(db.String(64))
    body_hash = db.Column(db.String(64))


class CreditNote(Adjustment, db.Model):
    __tablename__ = "credit_notes"
    number = db.Column(db.String(80), nullable=False)
    reason = db.Column(db.String(500), nullable=False)
    balance = db.Column(ExactDecimal(3), nullable=False)
    tax = db.Column(ExactDecimal(3), nullable=False)
    lines = db.Column(db.JSON, nullable=False)
    taxes = db.Column(db.JSON, nullable=False)
    __table_args__ = (
        UniqueConstraint("organization_id", "number"),
        UniqueConstraint("invoice_id", "request_hash"),
        CheckConstraint("amount > 0 AND tax >= 0 AND tax <= amount AND balance >= 0 AND refundable >= 0",
                        name="valid_credit"),
    )


class Refund(Adjustment, db.Model):
    __tablename__ = "refunds"
    method = db.Column(db.String(80), nullable=False)
    reference = db.Column(db.String(240), nullable=False)
    __table_args__ = (
        UniqueConstraint("invoice_id", "request_hash"),
        CheckConstraint("amount > 0 AND refundable >= 0", name="valid_refund"),
    )


class InvoiceReminder(TenantRecord, db.Model):
    """A dated letter, linked to one immutable issued invoice, with amounts at creation."""
    __tablename__ = "invoice_reminders"
    invoice_id = db.Column(db.ForeignKey("invoices.id"), nullable=False)
    level = db.Column(db.Integer, nullable=False)
    issued_on = db.Column(db.Date, nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    title = db.Column(db.String(100), nullable=False)
    body = db.Column(db.Text, nullable=False)
    fee = db.Column(ExactDecimal(3), nullable=False)
    previous_fees = db.Column(ExactDecimal(3), nullable=False)
    received = db.Column(ExactDecimal(3), nullable=False)
    credited = db.Column(ExactDecimal(3), nullable=False, default=Decimal("0"), server_default="0")
    request_hash = db.Column(db.String(64))
    body_hash = db.Column(db.String(64))
    __table_args__ = (
        UniqueConstraint("invoice_id", "level"),
        UniqueConstraint("invoice_id", "request_hash"),
        CheckConstraint("level BETWEEN 1 AND 3", name="valid_stage"),
        CheckConstraint("fee >= 0 AND previous_fees >= 0 AND received >= 0", name="nonnegative"),
    )


class InvoiceItem(TenantRecord, db.Model):
    __tablename__ = "invoice_items"
    invoice_id = db.Column(db.ForeignKey("invoices.id"), nullable=False)
    product_id = db.Column(db.ForeignKey("products.id"))
    position = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=False)
    unit = db.Column(db.String(40), nullable=False)
    price = db.Column(ExactDecimal(4), nullable=False)
    quantity = db.Column(ExactDecimal(4), nullable=False)
    tax = db.Column(ExactDecimal(3), nullable=False)
    taxes = db.Column(db.JSON(none_as_null=True))
    discount = db.Column(ExactDecimal(3), nullable=False)
    __table_args__ = (Index(None, "invoice_id", "position"),)


class InvoiceRevision(TenantRecord, db.Model):
    __tablename__ = "invoice_revisions"
    original_id = db.Column(db.ForeignKey("invoices.id"), nullable=False, unique=True)
    replacement_id = db.Column(db.ForeignKey("invoices.id"), nullable=False, unique=True)
    reason = db.Column(db.String(500), nullable=False)


class Payment(TenantRecord, db.Model):
    __tablename__ = "payments"
    invoice_id = db.Column(db.ForeignKey("invoices.id"), nullable=False, index=True)
    invoice = db.relationship("Invoice", back_populates="payments")
    date = db.Column(db.Date, nullable=False)
    method = db.Column(db.String(80), nullable=False)
    amount = db.Column(ExactDecimal(3), nullable=False)
    reference = db.Column(db.String(240), nullable=False)
    reverses_id = db.Column(db.ForeignKey("payments.id"), unique=True)
    reversal = db.relationship("Payment", uselist=False, foreign_keys=[reverses_id],
                               lazy="selectin", join_depth=1)
    __table_args__ = (CheckConstraint(
        "(amount > 0 AND reverses_id IS NULL) OR (amount < 0 AND reverses_id IS NOT NULL)",
        name="signed_amount"),)


class BankImport(TenantRecord, db.Model):
    """Confirmed review snapshots only. Never store the XML or account number."""
    __tablename__ = "bank_imports"
    actor_id = db.Column(db.ForeignKey("users.id"), nullable=False)
    confirmation = db.Column(db.String(64), nullable=False)
    kind = db.Column(db.String(32), nullable=False)
    account = db.Column(db.String(24), nullable=False)
    currency = db.Column(db.String(3), nullable=False)
    skipped = db.Column(db.Integer, nullable=False)
    count = db.Column(db.Integer, nullable=False)
    applied_count = db.Column(db.Integer, nullable=False)
    rows = db.deferred(db.Column(db.JSON, nullable=False))
    __table_args__ = (UniqueConstraint("organization_id", "confirmation"),)


class BankPosting(TenantRecord, db.Model):
    __tablename__ = "bank_postings"
    import_id = db.Column(db.ForeignKey("bank_imports.id"), nullable=False)
    payment_id = db.Column(db.ForeignKey("payments.id"), nullable=False, unique=True)
    gross = db.Column(ExactDecimal(3), nullable=False)
    fingerprint = db.Column(db.String(64), nullable=False)
    __table_args__ = (Index(None, "organization_id", "fingerprint"),)


class BankIdentifier(TenantRecord, db.Model):
    """One posting can appear with several bank identifiers across 053 and 054."""
    __tablename__ = "bank_identifiers"
    posting_id = db.Column(db.ForeignKey("bank_postings.id"), nullable=False, index=True)
    digest = db.Column(db.String(64), nullable=False)
    __table_args__ = (UniqueConstraint("organization_id", "digest"),)


class Attachment(TenantRecord, db.Model):
    __tablename__ = "attachments"
    invoice_id = db.Column(db.ForeignKey("invoices.id"), index=True)
    name = db.Column(db.String(160), nullable=False)
    mime_type = db.Column(db.String(32), nullable=False)
    content = db.deferred(db.Column(db.LargeBinary, nullable=False))
    # Pre-existing files were sent separately. Keep links to historical PDFs unchanged.
    append_to_pdf = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    page_count = db.Column(db.Integer)


class AuditEvent(TenantRecord, db.Model):
    __tablename__ = "audit_events"
    __table_args__ = (Index(None, "actor_id", "action", "created_at"),)
    invoice_id = db.Column(db.ForeignKey("invoices.id"), index=True)
    actor_id = db.Column(db.ForeignKey("users.id"))
    action = db.Column(db.String(64), nullable=False)
    details = db.Column(db.JSON, nullable=False)


class PublicLink(TenantRecord, db.Model):
    __tablename__ = "public_links"
    invoice_id = db.Column(db.ForeignKey("invoices.id"), index=True, nullable=False)
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    revoked = db.Column(db.Boolean, nullable=False, default=False)
