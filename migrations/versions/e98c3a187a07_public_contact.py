"""Public operator and short-lived contact requests, independent of the login directory."""

from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a07"
down_revision = "e98c3a187a06"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "public_operator",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("address", sa.String(400), nullable=False),
        sa.Column("contact", sa.String(254), nullable=False),
    )
    op.create_table(
        "contact_requests",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("topic", sa.String(16), nullable=False),
        sa.Column("language", sa.String(2), nullable=False),
    )
    op.create_index("ix_contact_requests_created_at", "contact_requests", ["created_at"])


def downgrade():
    op.drop_table("contact_requests")
    op.drop_table("public_operator")
