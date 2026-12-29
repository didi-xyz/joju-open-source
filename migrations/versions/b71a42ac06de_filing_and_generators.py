"""Invoice filing, linked receipts, payroll PDF history and dedicated API keys."""
from contextlib import contextmanager

from alembic import op
import sqlalchemy as sa

revision = "b71a42ac06de"
down_revision = "9e873d0f41ac"
branch_labels = None
depends_on = None


@contextmanager
def _schema_change():
    """Protect referencing rows during SQLite's required invoice table copy."""
    if op.get_bind().dialect.name != "sqlite":
        yield
        return
    with op.get_context().autocommit_block():
        conn = op.get_bind()
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            conn.exec_driver_sql("SAVEPOINT filing")
            try:
                yield
                if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
                    raise RuntimeError("Foreign keys inconsistent after rebuilding invoices.")
            except BaseException:
                conn.exec_driver_sql("ROLLBACK TO filing")
                raise
            finally:
                conn.exec_driver_sql("RELEASE filing")
        finally:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def _tenant():
    return (
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def upgrade():
    with _schema_change():
        with op.batch_alter_table("invoices", table_kwargs={"sqlite_autoincrement": True}) as batch:
            batch.add_column(sa.Column("filing", sa.String(10), nullable=False, server_default="active"))
            batch.create_check_constraint("valid_filing", "filing IN ('active', 'archived', 'trash')")
        op.add_column("receipts", sa.Column("via_expense", sa.Boolean, nullable=False, server_default=sa.false()))
        op.add_column("api_keys", sa.Column("scope", sa.String(16), nullable=False, server_default="invoices"))
        op.add_column("api_keys", sa.Column("can_manage", sa.Boolean, nullable=False, server_default=sa.false()))
        op.execute("UPDATE api_keys SET scope='bank' WHERE can_reconcile")
        op.create_table("generated_payslips", *_tenant(),
            sa.Column("employee_id", sa.Integer, sa.ForeignKey("employees.id"), nullable=False),
            sa.Column("created_by", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
            sa.Column("period_end", sa.Date, nullable=False),
            sa.Column("snapshot", sa.JSON, nullable=False),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.UniqueConstraint("organization_id", "fingerprint"))
        op.create_table("api_expenses", *_tenant(),
            sa.Column("key_id", sa.Integer, sa.ForeignKey("api_keys.id"), nullable=False),
            sa.Column("expense_id", sa.Integer, sa.ForeignKey("expenses.id"), nullable=False, unique=True),
            sa.Column("idempotency_hash", sa.String(64), nullable=False),
            sa.Column("body_hash", sa.String(64), nullable=False),
            sa.UniqueConstraint("key_id", "idempotency_hash"))


def downgrade():
    for query in ("SELECT 1 FROM generated_payslips", "SELECT 1 FROM api_expenses",
                  "SELECT 1 FROM invoices WHERE filing != 'active'", "SELECT 1 FROM receipts WHERE via_expense",
                  "SELECT 1 FROM api_keys WHERE scope NOT IN ('invoices', 'bank') OR can_manage"):
        if op.get_bind().execute(sa.text(query + " LIMIT 1")).first():
            raise RuntimeError("Downgrade would discard history or change access rights.")
    with _schema_change():
        op.drop_table("api_expenses")
        op.drop_table("generated_payslips")
        op.drop_column("api_keys", "can_manage")
        op.drop_column("api_keys", "scope")
        op.drop_column("receipts", "via_expense")
        with op.batch_alter_table("invoices") as batch:
            batch.drop_constraint(op.f("ck_invoices_valid_filing"), type_="check")
            batch.drop_column("filing")
