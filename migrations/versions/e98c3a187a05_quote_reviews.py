"""Freeze the exact shared quote, and store at most one signed acceptance."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a05"
down_revision = "e98c3a187a04"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("quote_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id"), nullable=False, unique=True),
        sa.Column("pdf", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("binding", sa.String(64), nullable=False))
    op.create_index("ix_quote_reviews_organization_id", "quote_reviews", ["organization_id"])

    op.create_table("quote_signatures",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("quote_reviews.id"), nullable=False, unique=True),
        sa.Column("link_id", sa.Integer(), sa.ForeignKey("public_links.id"), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("consent", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False))
    op.create_index("ix_quote_signatures_organization_id", "quote_signatures", ["organization_id"])


def downgrade():
    op.drop_table("quote_signatures")
    op.drop_table("quote_reviews")
