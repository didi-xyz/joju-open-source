"""Private history of authenticated payslip submissions."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a08"
down_revision = "e98c3a187a07"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("payslip_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payslip_id", sa.Integer(), sa.ForeignKey("payslips.id")),
        sa.Column("generated_id", sa.Integer(), sa.ForeignKey("generated_payslips.id")),
        sa.Column("sender", sa.String(254), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("last_id", sa.Integer(), nullable=False),
        sa.UniqueConstraint("organization_id", "request_hash"),
        sa.CheckConstraint("(payslip_id IS NULL) <> (generated_id IS NULL)", name="one_slip"))
    for name in ("organization_id", "payslip_id", "generated_id"):
        op.create_index("ix_payslip_deliveries_" + name, "payslip_deliveries", [name])


def downgrade():
    op.drop_table("payslip_deliveries")
