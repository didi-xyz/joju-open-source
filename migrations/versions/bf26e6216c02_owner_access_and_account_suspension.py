"""Separate platform owner credentials, audit trail and account suspension."""

from alembic import op
import sqlalchemy as sa

revision = "bf26e6216c02"
down_revision = "e571ad468018"
branch_labels = None
depends_on = None


def upgrade():
    stamp = sa.DateTime(timezone=True)
    op.add_column("users", sa.Column("disabled_at", stamp))
    op.add_column("users", sa.Column("auth_changed_at", stamp))
    op.add_column("users", sa.Column("auth_version", sa.Integer(), server_default="0", nullable=False))
    op.create_index("ix_audit_events_actor_id_action_created_at", "audit_events",
                    ["actor_id", "action", "created_at"])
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
    op.create_table("admin_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("user_id", sa.Integer(), index=True),
        sa.Column("created_at", stamp, nullable=False, index=True),
        sa.Column("details", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("admin_events")
    op.drop_table("admin_setups")
    op.drop_table("admin_owner")
    op.drop_index("ix_audit_events_actor_id_action_created_at", table_name="audit_events")
    op.drop_column("users", "auth_version")
    op.drop_column("users", "auth_changed_at")
    op.drop_column("users", "disabled_at")
