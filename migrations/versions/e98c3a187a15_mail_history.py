"""Preserve historical delivery entries and make Sent copies opt-in per mailbox."""
import sqlalchemy as sa
from alembic import op

revision = "e98c3a187a15"
down_revision = "e98c3a187a14"
branch_labels = None
depends_on = None

SENDERS = ("company_mailboxes", "company_mail_senders")


def upgrade():
    for name in SENDERS:
        op.add_column(name, sa.Column("sent_host", sa.String(253)))
        op.add_column(name, sa.Column("sent_credential", sa.Text()))
    op.add_column("document_deliveries", sa.Column("additional_to", sa.JSON()))
    op.add_column("document_deliveries", sa.Column("subject", sa.String(240)))
    op.add_column("document_deliveries", sa.Column("sent_at", sa.DateTime(timezone=True)))
    op.add_column("document_deliveries", sa.Column("sent_copy", sa.String(16)))


def downgrade():
    if op.get_bind().execute(sa.text(
            "SELECT 1 FROM document_deliveries WHERE additional_to IS NOT NULL OR subject IS NOT NULL "
            "OR sent_at IS NOT NULL OR sent_copy IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Downgrade would discard email history.")
    for name in SENDERS:
        if op.get_bind().execute(sa.text(f"SELECT 1 FROM {name} WHERE sent_host IS NOT NULL LIMIT 1")).first():
            raise RuntimeError("Disable Sent copies before downgrading.")
    for name in SENDERS:
        op.drop_column(name, "sent_credential")
        op.drop_column(name, "sent_host")
    for name in ("additional_to", "subject", "sent_at", "sent_copy"):
        op.drop_column("document_deliveries", name)
