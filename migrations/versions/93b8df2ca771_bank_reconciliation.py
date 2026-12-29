"""Booked statement imports and append-only payment reversals."""

from alembic import op
import sqlalchemy as sa

revision = "93b8df2ca771"
down_revision = "e10ac3607d24"
branch_labels = None
depends_on = None


def tenant():
    return (
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def upgrade():
    op.add_column("api_keys", sa.Column("can_reconcile", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("payments") as batch:
        batch.add_column(sa.Column("reverses_id", sa.Integer()))
        batch.create_foreign_key("fk_payments_reverses_id_payments", "payments", ["reverses_id"], ["id"])
        batch.create_unique_constraint("uq_payments_reverses_id", ["reverses_id"])
        batch.drop_constraint(op.f("ck_payments_positive"), type_="check")
        batch.create_check_constraint(op.f("ck_payments_signed_amount"),
            "(amount > 0 AND reverses_id IS NULL) OR (amount < 0 AND reverses_id IS NOT NULL)")
    op.create_table("bank_imports", *tenant(),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("confirmation", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("account", sa.String(24), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("skipped", sa.Integer(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("applied_count", sa.Integer(), nullable=False),
        sa.Column("rows", sa.JSON(), nullable=False),
        sa.UniqueConstraint("organization_id", "confirmation"))
    op.create_table("bank_postings", *tenant(),
        sa.Column("import_id", sa.Integer(), sa.ForeignKey("bank_imports.id"), nullable=False),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id"), nullable=False, unique=True),
        sa.Column("gross", sa.Numeric(18, 3).with_variant(sa.BigInteger(), "sqlite"), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False))
    op.create_index("ix_bank_postings_organization_id_fingerprint", "bank_postings", ["organization_id", "fingerprint"])
    op.create_table("bank_identifiers", *tenant(),
        sa.Column("posting_id", sa.Integer(), sa.ForeignKey("bank_postings.id"), nullable=False, index=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.UniqueConstraint("organization_id", "digest"))


def downgrade():
    for table in ("bank_imports", "payments WHERE reverses_id IS NOT NULL", "api_keys WHERE can_reconcile"):
        if op.get_bind().execute(sa.text("SELECT 1 FROM " + table + " LIMIT 1")).first():
            raise RuntimeError("Cannot discard bank history, reversals or scoped API keys.")
    for table in ("bank_identifiers", "bank_postings", "bank_imports"):
        op.drop_table(table)
    with op.batch_alter_table("payments") as batch:
        batch.drop_constraint(op.f("ck_payments_signed_amount"), type_="check")
        batch.drop_constraint("fk_payments_reverses_id_payments", type_="foreignkey")
        batch.drop_constraint("uq_payments_reverses_id", type_="unique")
        batch.drop_column("reverses_id")
        batch.create_check_constraint(op.f("ck_payments_positive"), "amount > 0")
    op.drop_column("api_keys", "can_reconcile")
