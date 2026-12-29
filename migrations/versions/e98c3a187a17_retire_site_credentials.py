"""Retire site-wide login and pending setup credentials. Preserve audit history."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a17"
down_revision = "e98c3a187a16"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("admin_setups")
    op.drop_table("admin_owner")


def downgrade():
    # Only the empty schema can be restored. Never reinstate old login credentials.
    stamp = sa.DateTime(timezone=True)
    op.create_table("admin_owner",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("owner_digest", sa.String(64), nullable=False),
        sa.Column("password_hash", sa.String(256), nullable=False),
        sa.Column("encrypted_totp", sa.String(256), nullable=False),
        sa.Column("last_step", sa.BigInteger(), nullable=False),
        sa.Column("recovery_digests", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", stamp, nullable=False),
        sa.Column("session_digest", sa.String(64)),
        sa.Column("session_started", stamp),
        sa.Column("last_seen", stamp),
        sa.CheckConstraint("id = 1", name="singleton"))
    op.create_table("admin_setups",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("owner_digest", sa.String(64), nullable=False),
        sa.Column("code_digest", sa.String(64)),
        sa.Column("encrypted_totp", sa.String(256)),
        sa.Column("recovery_version", sa.Integer()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", stamp, nullable=False, index=True))
