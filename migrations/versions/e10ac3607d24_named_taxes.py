"""Named tax snapshots and multiple company defaults."""

from alembic import op
import sqlalchemy as sa

revision = "e10ac3607d24"
down_revision = "f295fcff3211"
branch_labels = None
depends_on = None

_OLD = "uq_tax_rates_organization_id_rate"
_NEW = "uq_tax_rates_organization_id_rate_name"


def upgrade():
    # Keep historical single tax values, including zero and inherited product rates.
    for table in ("products", "invoice_items"):
        op.add_column(table, sa.Column("taxes", sa.JSON(none_as_null=True), nullable=True))
    with op.batch_alter_table("tax_rates") as batch:
        batch.drop_index("uq_tax_rates_default")
        batch.drop_constraint(op.f(_OLD), type_="unique")
        batch.create_unique_constraint(op.f(_NEW), ["organization_id", "rate", "name"])


def downgrade():
    # Older versions would lose the names or silently apply the wrong defaults.
    connection = op.get_bind()
    checks = (
        "SELECT 1 FROM products WHERE taxes IS NOT NULL LIMIT 1",
        "SELECT 1 FROM invoice_items WHERE taxes IS NOT NULL LIMIT 1",
        "SELECT 1 FROM tax_rates WHERE is_default GROUP BY organization_id HAVING COUNT(*) > 1 LIMIT 1",
        "SELECT 1 FROM tax_rates GROUP BY organization_id, rate HAVING COUNT(*) > 1 LIMIT 1",
    )
    if any(connection.execute(sa.text(query)).first() for query in checks):
        raise RuntimeError("The earlier schema cannot preserve named taxes or multiple defaults.")
    with op.batch_alter_table("tax_rates") as batch:
        batch.drop_constraint(op.f(_NEW), type_="unique")
        batch.create_unique_constraint(op.f(_OLD), ["organization_id", "rate"])
    op.create_index("uq_tax_rates_default", "tax_rates", ["organization_id"], unique=True,
                    sqlite_where=sa.text("is_default IS 1"), postgresql_where=sa.text("is_default IS TRUE"))
    for table in ("invoice_items", "products"):
        op.drop_column(table, "taxes")
