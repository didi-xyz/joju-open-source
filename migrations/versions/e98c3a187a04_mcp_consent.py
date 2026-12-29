"""Single-use MCP authorization codes and opaque access tokens."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a04"
down_revision = "e98c3a187a03"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("mcp_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("key_id", sa.Integer(), sa.ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=False),
        sa.Column("binding", sa.String(64), nullable=False),
        sa.Column("challenge", sa.String(43), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_hash", sa.String(64), unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_mcp_grants_organization_id", "mcp_grants", ["organization_id"])
    op.create_index("ix_mcp_grants_expires_at", "mcp_grants", ["expires_at"])


def downgrade():
    # Access grants are short-lived and never converted into static keys.
    op.drop_table("mcp_grants")
