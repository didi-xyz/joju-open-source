"""Employees, immutable salary statements and dated expense schedules."""
from alembic import op
import sqlalchemy as sa

revision = "9e873d0f41ac"
down_revision = "93b8df2ca771"
branch_labels = None
depends_on = None


def tenant():
    return (
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def upgrade():
    currency = sa.Numeric(18, 3).with_variant(sa.BigInteger(), "sqlite")
    op.create_table("employees", *tenant(),
        sa.Column("number", sa.String(32)),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("organization_id", "number"))
    op.create_table("payslips", *tenant(),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("cost", sa.Numeric(18, 2).with_variant(sa.BigInteger(), "sqlite"), nullable=False),
        sa.Column("voided_at", sa.DateTime(timezone=True)),
        sa.Column("voided_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.UniqueConstraint("organization_id", "employee_id", "period_end", "revision"),
        sa.CheckConstraint("cost >= 0 AND revision > 0", name="valid_cost"))
    op.create_index("uq_payslip_active", "payslips", ["organization_id", "employee_id", "period_end"],
                    unique=True, sqlite_where=sa.text("voided_at IS NULL"), postgresql_where=sa.text("voided_at IS NULL"))
    op.create_index("ix_payslips_organization_id_period_end", "payslips", ["organization_id", "period_end"])
    op.create_table("expenses", *tenant(),
        sa.Column("label", sa.String(160), nullable=False),
        sa.Column("supplier", sa.String(160), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("amount", currency, nullable=False),
        sa.Column("vat", currency),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date()),
        sa.Column("frequency", sa.String(12), nullable=False),
        sa.Column("anchor_day", sa.Integer(), nullable=False),
        sa.Column("receipt_id", sa.Integer(), sa.ForeignKey("receipts.id", ondelete="SET NULL"), unique=True),
        sa.Column("note", sa.String(1000), nullable=False),
        sa.Column("voided", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint("amount > 0 AND (vat IS NULL OR (vat >= 0 AND vat <= amount))", name="valid_amount"))
    op.create_index("ix_expenses_organization_id_start_date_end_date", "expenses",
                    ["organization_id", "start_date", "end_date"])


def downgrade():
    for table in ("payslips", "employees", "expenses"):
        if op.get_bind().execute(sa.text("SELECT 1 FROM " + table + " LIMIT 1")).first():
            raise RuntimeError("Refusing to discard payroll or expense data.")
    for table in ("expenses", "payslips", "employees"):
        op.drop_table(table)
