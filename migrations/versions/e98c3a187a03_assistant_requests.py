"""Pending external proposals and replay protection for owner decisions."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a03"
down_revision = "e98c3a187a02"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("assistant_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("key_id", sa.Integer(), sa.ForeignKey("api_keys.id"), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("payload", sa.JSON(none_as_null=True)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("result_id", sa.Integer()),
        sa.UniqueConstraint("key_id", "request_hash"))
    op.create_index("ix_assistant_requests_organization_id", "assistant_requests", ["organization_id"])
    op.create_index("ix_assistant_pending", "assistant_requests", ["organization_id", "state", "id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM assistant_requests LIMIT 1")).first():
        raise RuntimeError("Preserve approval history and replay protection before downgrading.")
    op.drop_table("assistant_requests")
