"""Optional limits, grants and compact activity history for API connections."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a02"
down_revision = "e98c3a187a01"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.add_column("api_keys", sa.Column("permissions", sa.JSON(none_as_null=True)))
    op.add_column("api_keys", sa.Column("max_amount", sa.String(20)))
    op.add_column("api_keys", sa.Column("limit_currency", sa.String(3)))
    op.add_column("api_keys", sa.Column("recent_activity", sa.JSON(none_as_null=True)))


def downgrade():
    controlled = sa.text("SELECT 1 FROM api_keys WHERE revoked_at IS NULL AND "
                         "(expires_at IS NOT NULL OR permissions IS NOT NULL OR max_amount IS NOT NULL "
                         "OR scope IN ('assistant', 'receipt_upload')) LIMIT 1")
    if op.get_bind().execute(controlled).first():
        raise RuntimeError("Revoke controlled keys before downgrading API permissions.")
    for name in ("recent_activity", "limit_currency", "max_amount", "permissions", "expires_at"):
        op.drop_column("api_keys", name)
