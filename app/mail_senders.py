"""Additional SMTP accounts share the company's templates and sending permissions."""
from flask import abort

from .access import org_id, scoped
from .extensions import db
from .validation import email


class MailSender(db.Model):
    __tablename__ = "company_mail_senders"
    organization_id = db.Column(db.ForeignKey("company_mailboxes.organization_id", ondelete="CASCADE"),
                                primary_key=True)
    address = db.Column(db.String(254), primary_key=True)
    host = db.Column(db.String(253), nullable=False)
    port = db.Column(db.Integer, nullable=False)
    credential = db.Column(db.Text, nullable=False)
    sent_host = db.Column(db.String(253))
    sent_credential = db.Column(db.Text)
    __table_args__ = (db.CheckConstraint("port IN (465, 587)", name="smtp_port"),)


def sender_addresses(box):
    """Only expose login addresses to the composer. The first is the default."""
    if box is None:
        return []
    if box.organization_id != org_id():
        abort(404)
    rows = scoped(MailSender).with_entities(MailSender.address).order_by(MailSender.address)
    return [box.address, *(row.address for row in rows)]


def resolve_sender(box, address=None, *, lock=False):
    """Resolve only stored connections. A stale selection cannot fall back to the default."""
    if box is None:
        abort(409, "Connect your company mailbox first.")
    if box.organization_id != org_id():
        abort(404)
    if address is None:
        return box
    address = email(address)
    if address == box.address:
        return box
    query = scoped(MailSender).filter_by(address=address)
    if lock:
        query = query.populate_existing().with_for_update()
    sender = query.one_or_none()
    if sender is None:
        raise ValueError("Choose a connected sender address.")
    return sender
