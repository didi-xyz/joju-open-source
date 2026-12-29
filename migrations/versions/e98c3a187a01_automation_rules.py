"""Opt-in invoice schedules and private owner inbox preferences."""

from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a01"
down_revision = "b71a42ac06de"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("automation_settings",
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False))
    op.create_table("invoice_schedules",
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("next_date", sa.Date(), nullable=False),
        sa.Column("anchor", sa.Integer(), nullable=False),
        sa.Column("last_month", sa.Date()),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("anchor BETWEEN 1 AND 31", name="valid_anchor"))
    op.create_index("ix_invoice_schedules_enabled_next_date", "invoice_schedules", ["enabled", "next_date"])
    op.create_table("inbox_snoozes",
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("document_version", sa.Integer(), nullable=False),
        sa.Column("until", sa.Date(), nullable=False))


def downgrade():
    op.drop_table("inbox_snoozes")
    op.drop_table("invoice_schedules")
    op.drop_table("automation_settings")
