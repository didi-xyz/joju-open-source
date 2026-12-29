"""Subscription settings and a transactional webhook outbox."""
import sqlalchemy as sa
from alembic import op

revision = "e98c3a187a10"
down_revision = "e98c3a187a09"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("url_digest", sa.String(64), nullable=False),
        sa.Column("credential", sa.Text(), nullable=False),
        sa.Column("events", sa.JSON, nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("organization_id", "url_digest"),
        sa.UniqueConstraint("organization_id", "id"),
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("endpoint_id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(36), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True)),
        sa.Column("last_code", sa.Integer()),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("claim", sa.String(32)),
        sa.ForeignKeyConstraint(["organization_id", "endpoint_id"],
                                ["webhook_endpoints.organization_id", "webhook_endpoints.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "endpoint_id", "event_id"),
    )
    op.create_index(None, "webhook_deliveries", ["next_at", "id"])
    op.create_index(None, "webhook_deliveries", ["created_at"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM webhook_endpoints LIMIT 1")).first():
        raise RuntimeError("Remove webhook subscriptions before downgrading.")
    op.drop_table("webhook_deliveries")
    op.drop_table("webhook_endpoints")
