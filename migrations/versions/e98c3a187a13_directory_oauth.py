"""Directory synchronization IDs, transaction retry markers and SaaS grants."""
import sqlalchemy as sa
from alembic import op

revision = "e98c3a187a13"
down_revision = "e98c3a187a12"
branch_labels = None
depends_on = None


def _tenant(name, *columns):
    op.create_table(name,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        *columns)
    op.create_index("ix_"+name+"_organization_id", name, ["organization_id"])


def upgrade():
    # Columns are nullable to allow older web workers to complete in-flight writes.
    for name in ("customers", "products"):
        op.add_column(name, sa.Column("external_id", sa.String(128)))
        op.add_column(name, sa.Column("updated_at", sa.DateTime(timezone=True)))
        op.create_index("ix_"+name+"_org_updated", name, ["organization_id", "updated_at"])
        op.create_index("uq_"+name+"_org_external_id", name, ["organization_id", "external_id"], unique=True)
    op.add_column("products", sa.Column("sku", sa.String(128)))
    op.create_index("uq_products_org_sku", "products", ["organization_id","sku"], unique=True)
    _tenant("api_mutations",
        sa.Column("key_id", sa.Integer(), sa.ForeignKey("api_keys.id",ondelete="CASCADE"), nullable=False),
        sa.Column("request_hash",sa.String(64), nullable=False),
        sa.Column("body_hash",sa.String(64), nullable=False),
        sa.Column("records",sa.JSON(), nullable=False),
        sa.UniqueConstraint("key_id","request_hash"))
    _tenant("partner_clients",
        sa.Column("name",sa.String(64),nullable=False),
        sa.Column("identifier",sa.String(40),nullable=False,unique=True),
        sa.Column("redirect_uri",sa.String(500),nullable=False),
        sa.Column("secret_hash",sa.String(64),nullable=False),
        sa.Column("revoked_at",sa.DateTime(timezone=True)))
    _tenant("partner_grants",
        sa.Column("key_id",sa.Integer(),sa.ForeignKey("api_keys.id",ondelete="CASCADE"),nullable=False,unique=True),
        sa.Column("client",sa.String(40),nullable=False),
        sa.Column("challenge",sa.String(43),nullable=False),
        sa.Column("code_hash",sa.String(64),nullable=False,unique=True),
        sa.Column("token_hash",sa.String(64),unique=True),
        sa.Column("refresh_hash",sa.String(64),unique=True),
        sa.Column("access_expires",sa.DateTime(timezone=True)))
    op.create_index("ix_partner_grants_client","partner_grants",["client"])


def downgrade():
    for name in ("partner_grants","partner_clients","api_mutations"):
        op.drop_table(name)
    op.drop_index("uq_products_org_sku",table_name="products")
    op.drop_column("products","sku")
    for name in ("products","customers"):
        op.drop_index("uq_"+name+"_org_external_id",table_name=name)
        op.drop_index("ix_"+name+"_org_updated",table_name=name)
        op.drop_column(name,"updated_at")
        op.drop_column(name,"external_id")
