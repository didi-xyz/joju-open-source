"""Invoice credit notes, refunds and historical reminder balances."""
import sqlalchemy as sa
from alembic import op

revision = "e98c3a187a11"
down_revision = "e98c3a187a10"
branch_labels = None
depends_on = None


def upgrade():
    amount = sa.Numeric(18, 3).with_variant(sa.BigInteger(), "sqlite")
    for table, field in (("invoices", "credited"), ("invoices", "refunded"), ("invoice_reminders", "credited")):
        op.add_column(table, sa.Column(field, amount, nullable=False, server_default="0"))
    for table in ("credit_notes", "refunds"):
        specifics = [
            sa.Column("number", sa.String(80), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("balance", amount, nullable=False),
            sa.Column("tax", amount, nullable=False),
            sa.Column("lines", sa.JSON(), nullable=False),
            sa.Column("taxes", sa.JSON(), nullable=False),
            sa.UniqueConstraint("organization_id", "number"),
            sa.CheckConstraint("amount > 0 AND tax >= 0 AND tax <= amount AND balance >= 0 AND refundable >= 0",
                               name="valid_credit"),
        ] if table == "credit_notes" else [
            sa.Column("method", sa.String(80), nullable=False),
            sa.Column("reference", sa.String(240), nullable=False),
            sa.CheckConstraint("amount > 0 AND refundable >= 0", name="valid_refund"),
        ]
        op.create_table(
            table,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id"), nullable=False),
            sa.Column("date", sa.Date(), nullable=False),
            sa.Column("amount", amount, nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("refundable", amount, nullable=False),
            sa.Column("request_hash", sa.String(64)),
            sa.Column("body_hash", sa.String(64)),
            sa.UniqueConstraint("invoice_id", "request_hash"),
            *specifics,
        )
        op.create_index(None, table, ["organization_id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM credit_notes LIMIT 1")).first():
        raise RuntimeError("Cannot discard issued credit notes.")
    op.drop_table("refunds")
    op.drop_table("credit_notes")
    op.drop_column("invoice_reminders", "credited")
    op.drop_column("invoices", "refunded")
    op.drop_column("invoices", "credited")
