"""Add acceptance evidence without implying agreement by existing users."""
import sqlalchemy as sa
from alembic import op

revision = "e98c3a187a16"
down_revision = "e98c3a187a15"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("legal_acceptances",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("terms_version", sa.String(32), nullable=False),
        sa.Column("dpa_version", sa.String(32)),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_legal_acceptances_user_id", "legal_acceptances", ["user_id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM legal_acceptances LIMIT 1")).first():
        raise RuntimeError("Downgrade would remove acceptance history.")
    op.drop_table("legal_acceptances")
