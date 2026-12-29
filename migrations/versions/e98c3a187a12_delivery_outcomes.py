"""Document recipients, SMTP delivery outcomes and manual replay counters."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a12"
down_revision = "e98c3a187a11"
branch_labels = None
depends_on = None


def upgrade():
    for field in ("cc", "bcc", "failures"):
        op.add_column("document_deliveries", sa.Column(field, sa.JSON()))
    op.add_column("document_deliveries", sa.Column("dsn_requested", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("webhook_deliveries", sa.Column("replays", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM webhook_deliveries WHERE replays > 0 LIMIT 1")).first():
        raise RuntimeError("Downgrade would discard webhook replays.")
    if op.get_bind().execute(sa.text(
            "SELECT 1 FROM document_deliveries WHERE cc IS NOT NULL OR bcc IS NOT NULL OR "
            "failures IS NOT NULL OR dsn_requested OR status NOT IN ('accepted','failed','unknown') LIMIT 1")).first():
        raise RuntimeError("Downgrade would discard delivery history.")
    for field in ("dsn_requested", "failures", "bcc", "cc"):
        op.drop_column("document_deliveries", field)
    op.drop_column("webhook_deliveries", "replays")
