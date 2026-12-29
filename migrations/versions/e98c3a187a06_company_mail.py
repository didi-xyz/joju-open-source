"""Opt-in company SMTP, submission ledger and recurring invoice controls."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a06"
down_revision = "e98c3a187a05"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("invoice_schedules", sa.Column("months", sa.Integer(), server_default="1", nullable=False))
    op.add_column("invoice_schedules", sa.Column("auto_issue", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_table("company_mailboxes",
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("address", sa.String(254), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("credential", sa.Text(), nullable=False),
        sa.Column("templates", sa.JSON(), nullable=False),
        sa.Column("allow_staff", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False))
    op.create_table("document_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reminder_id", sa.Integer(), sa.ForeignKey("invoice_reminders.id", ondelete="CASCADE")),
        sa.Column("sender", sa.String(254), nullable=False),
        sa.Column("recipient", sa.String(254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("organization_id", "request_hash"))
    op.create_index("ix_document_deliveries_organization_id_invoice_id", "document_deliveries", ["organization_id", "invoice_id"])
    op.create_table("invoice_followups",
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("next_date", sa.Date()),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.Column("claim", sa.String(64)),
        sa.Column("last_level", sa.Integer(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False))
    op.create_index("ix_invoice_followups_next_date", "invoice_followups", ["next_date"])


def downgrade():
    op.drop_table("invoice_followups")
    op.drop_table("document_deliveries")
    op.drop_table("company_mailboxes")
    op.drop_column("invoice_schedules", "auto_issue")
    op.drop_column("invoice_schedules", "months")
