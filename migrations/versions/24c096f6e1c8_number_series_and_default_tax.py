"""Independent invoice and quote numbers, optional product tax overrides.

Revision ID: 24c096f6e1c8
Revises: 6574942793a1
"""

from contextlib import contextmanager

from alembic import op
import sqlalchemy as sa


revision = "24c096f6e1c8"
down_revision = "6574942793a1"
branch_labels = None
depends_on = None


@contextmanager
def _schema_change():
    """Preserve links to invoices and products during SQLite table rebuilds."""
    if op.get_bind().dialect.name != "sqlite":
        yield
        return
    # SQLite otherwise rejects dropping a referenced table or silently clears
    # time_entries.invoice_id via ON DELETE SET NULL. Check every FK before
    # committing the rebuilt tables, including links from historical payments.
    with op.get_context().autocommit_block():
        connection = op.get_bind()
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            connection.exec_driver_sql("SAVEPOINT joju_series")
            try:
                yield
                if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
                    raise RuntimeError("Foreign key check failed after rebuilding invoice tables.")
            except BaseException:
                connection.exec_driver_sql("ROLLBACK TO joju_series")
                raise
            finally:
                connection.exec_driver_sql("RELEASE joju_series")
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def _preserve_numbering():
    # Keep active series and custom prefixes, without changing a single
    # document number or resetting either counter.
    connection = op.get_bind()
    profiles = sa.table("business_profiles", sa.column("organization_id", sa.Integer),
                        sa.column("details", sa.JSON))
    started = set(connection.execute(sa.text(
        "SELECT organization_id, kind FROM invoice_sequences WHERE value > 0"
    )))
    for oid, details in connection.execute(sa.select(profiles)):
        values = dict(details)
        if values.get("prefix") == "INV-" and (oid, "invoice") not in started:
            values["prefix"] = ""
        if (oid, "quote") in started:
            values.setdefault("quote_prefix", "Q-" if values.get("prefix") == "QUO-" else "QUO-")
        if values != details:
            connection.execute(profiles.update().where(profiles.c.organization_id == oid).values(details=values))


_TAX = sa.Numeric(precision=18, scale=3).with_variant(sa.BigInteger(), "sqlite")
_OLD = "uq_invoices_organization_id_number"
_NEW = "uq_invoices_organization_id_kind_number"


def upgrade():
    with _schema_change():
        with op.batch_alter_table("invoices") as batch:
            batch.drop_constraint(op.f(_OLD), type_="unique")
            batch.create_unique_constraint(op.f(_NEW), ["organization_id", "kind", "number"])
        with op.batch_alter_table("products") as batch:
            batch.alter_column("tax", existing_type=_TAX, nullable=True)
        op.add_column("tax_rates", sa.Column("is_default", sa.Boolean(), server_default=sa.false(), nullable=False))
        op.create_index("uq_tax_rates_default", "tax_rates", ["organization_id"], unique=True,
                        sqlite_where=sa.text("is_default IS 1"), postgresql_where=sa.text("is_default IS TRUE"))
        # Existing companies with multiple rates choose their own default.
        op.execute("UPDATE tax_rates SET is_default = TRUE WHERE organization_id IN "
                   "(SELECT organization_id FROM tax_rates GROUP BY organization_id HAVING COUNT(*) = 1)")
        # Products with the old implicit zero and no configured tax yet should
        # pick up the first rate added. Leave other existing overrides intact.
        op.execute("UPDATE products SET tax = NULL WHERE tax = 0 AND NOT EXISTS "
                   "(SELECT 1 FROM tax_rates WHERE tax_rates.organization_id = products.organization_id)")
        _preserve_numbering()


def downgrade():
    if op.get_bind().execute(sa.text(
        "SELECT 1 FROM invoices GROUP BY organization_id, number HAVING COUNT(*) > 1 LIMIT 1"
    )).first():
        raise RuntimeError("The old schema cannot represent matching invoice and quote numbers.")
    with _schema_change():
        op.execute("UPDATE products SET tax = COALESCE((SELECT rate FROM tax_rates "
                   "WHERE tax_rates.organization_id = products.organization_id AND is_default), 0) WHERE tax IS NULL")
        op.drop_index("uq_tax_rates_default", table_name="tax_rates")
        op.drop_column("tax_rates", "is_default")
        with op.batch_alter_table("products") as batch:
            batch.alter_column("tax", existing_type=_TAX, nullable=False)
        with op.batch_alter_table("invoices") as batch:
            batch.drop_constraint(op.f(_NEW), type_="unique")
            batch.create_unique_constraint(op.f(_OLD), ["organization_id", "number"])
