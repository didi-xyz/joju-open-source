"""Connect additional SMTP accounts without changing existing mailboxes."""
from alembic import op
import sqlalchemy as sa

revision = "e98c3a187a09"
down_revision = "e98c3a187a08"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "company_mail_senders",
        sa.Column("organization_id", sa.Integer(),
                  sa.ForeignKey("company_mailboxes.organization_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("address", sa.String(254), primary_key=True),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("credential", sa.Text(), nullable=False),
        sa.CheckConstraint("port IN (465, 587)", name="smtp_port"),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM company_mail_senders LIMIT 1")).first():
        raise RuntimeError("Disconnect additional SMTP accounts before downgrading.")
    op.drop_table("company_mail_senders")
