"""Invoice reminders and separately tracked reminder charges."""

from alembic import op
import sqlalchemy as sa

revision = "f295fcff3211"
down_revision = "bf26e6216c02"
branch_labels = None
depends_on = None


def upgrade():
    currency = sa.Numeric(18, 3).with_variant(sa.BigInteger(), "sqlite")
    op.add_column("invoices", sa.Column("reminder_count", sa.Integer(), nullable=False, server_default="0"))
    for name in ("reminder_fees", "fees_paid"):
        op.add_column("invoices", sa.Column(name, currency, nullable=False, server_default="0"))
    op.create_table("invoice_reminders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("fee", currency, nullable=False),
        sa.Column("previous_fees", currency, nullable=False),
        sa.Column("received", currency, nullable=False),
        sa.Column("request_hash", sa.String(64)),
        sa.Column("body_hash", sa.String(64)),
        sa.UniqueConstraint("invoice_id", "level"),
        sa.UniqueConstraint("invoice_id", "request_hash"),
        sa.CheckConstraint("level BETWEEN 1 AND 3", name="valid_stage"),
        sa.CheckConstraint("fee >= 0 AND previous_fees >= 0 AND received >= 0", name="nonnegative"))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM invoice_reminders LIMIT 1")).first():
        raise RuntimeError("Downgrade would discard reminder history and recorded fees.")
    op.drop_table("invoice_reminders")
    for name in ("fees_paid", "reminder_fees", "reminder_count"):
        op.drop_column("invoices", name)
