"""Account-wide access changes, independent of company memberships."""

from sqlalchemy import or_, select

from .extensions import db
from .models import EmailChallenge, User, utc_timestamp, utcnow


def set_suspended(user, disabled: bool):
    """Caller locks the user, checks admin rights, audits and commits once.

    Preserve memberships, accepted grants, business data and linked identities.
    A later reactivation requires a fresh login and new API keys/invitations.
    """
    from .auth import reserved_address
    from .integrations import ApiKey
    from .invitations import BookkeeperInvitation

    if not isinstance(disabled, bool) or reserved_address(user.email):
        raise ValueError("Invalid account status change.")
    counts = {"revoked_keys": 0, "revoked_invitations": 0, "revoked_challenges": 0}
    if (user.disabled_at is not None) == disabled:
        return counts
    now = utcnow()
    user.disabled_at = now if disabled else None
    user.auth_changed_at = now
    user.auth_version += 1
    db.session.flush()
    if disabled:
        counts["revoked_keys"] = ApiKey.query.filter_by(
            created_by=user.id, revoked_at=None,
        ).update({"revoked_at": now})
        pending = (
            BookkeeperInvitation.accepted_at.is_(None),
            BookkeeperInvitation.revoked_at.is_(None),
            or_(BookkeeperInvitation.created_by == user.id, BookkeeperInvitation.email == user.email),
        )
        # Also burn codes sent to other addresses for this user's pending grants.
        invitation_ids = select(BookkeeperInvitation.id).where(*pending)
        counts["revoked_challenges"] = EmailChallenge.query.filter(or_(
            EmailChallenge.email == user.email,
            EmailChallenge.payload["invite_id"].as_integer().in_(invitation_ids),
        )).delete(synchronize_session=False)
        counts["revoked_invitations"] = BookkeeperInvitation.query.filter(*pending).update({"revoked_at": now})
    return counts


def valid_account(user, version):
    # Before suspension support signed sessions had no version field.
    return bool(user and user.disabled_at is None and user.auth_version == version)


def current_flow(user, issued):
    """OAuth starts before we know the account, so check the original start time."""
    if not user or user.disabled_at is not None:
        return False
    cutoff = user.auth_changed_at
    return cutoff is None or issued > utc_timestamp(cutoff).timestamp()


def locked_account(**filters):
    """Serialize sensitive grants with suspension, without serializing readers."""
    return User.query.filter_by(**filters).populate_existing().with_for_update(read=True).first()
