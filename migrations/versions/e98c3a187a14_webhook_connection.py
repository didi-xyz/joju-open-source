"""Keep API-created webhook destinations bound to their originating connection."""
import sqlalchemy as sa
from alembic import op

revision = "e98c3a187a14"
down_revision = "e98c3a187a13"
branch_labels = None
depends_on = None


def upgrade():
    # All pre-existing endpoints were created by administrators in the UI.
    # SQLite supports an inline nullable reference without rebuilding this
    # parent table, which would cascade-delete queued deliveries.
    if op.get_bind().dialect.name == "sqlite":
        op.execute("ALTER TABLE webhook_endpoints ADD COLUMN api_key_id INTEGER "
                   "REFERENCES api_keys(id) ON DELETE CASCADE")
    else:
        op.add_column("webhook_endpoints", sa.Column(
            "api_key_id", sa.Integer(), sa.ForeignKey("api_keys.id", ondelete="CASCADE")))


def downgrade():
    if op.get_bind().execute(sa.text(
            "SELECT 1 FROM webhook_endpoints WHERE api_key_id IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Remove API-created webhook subscriptions before downgrading.")
    op.drop_column("webhook_endpoints", "api_key_id")
