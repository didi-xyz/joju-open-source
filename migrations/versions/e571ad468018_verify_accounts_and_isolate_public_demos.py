"""Verify email addresses, associate provider subjects and expire demo access."""

from alembic import op
import sqlalchemy as sa

revision = "e571ad468018"
down_revision = "24c096f6e1c8"
branch_labels = None
depends_on = None


def upgrade():
    # Existing accounts have never proved ownership. They verify on their next login.
    stamp = sa.DateTime(timezone=True)
    op.add_column("users", sa.Column("email_verified_at", stamp))
    op.create_table("email_challenges",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("email", sa.String(254), nullable=False, index=True),
        sa.Column("code_digest", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("sent_at", stamp, nullable=False),
        sa.Column("expires_at", stamp, nullable=False, index=True))
    op.create_table("oidc_identities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("issuer", sa.String(255), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.UniqueConstraint("provider", "issuer", "subject"),
        sa.UniqueConstraint("user_id", "provider"))
    op.create_table("demo_sessions",
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False, unique=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", stamp, nullable=False, index=True))


def downgrade():
    op.drop_table("demo_sessions")
    op.drop_table("oidc_identities")
    op.drop_table("email_challenges")
    op.drop_column("users", "email_verified_at")
