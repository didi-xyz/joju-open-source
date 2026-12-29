"""Durable, at-least-once delivery. No HTTP work happens inside business transactions."""

import base64
import hmac
import json
from datetime import timedelta
from http.client import HTTPException
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app
from sqlalchemy import and_, exists, or_

from . import webhook_transport
from .automations import AutomationSettings
from .extensions import db
from .models import utcnow
from .webhook_events import TEST, Attempt, Endpoint, blocked, owner_authorized

BACKOFF_MINUTES = (1, 5, 30, 120, 720)
KEEP = timedelta(days=30)
LEASE = timedelta(minutes=2)


def _key(oid, purpose):
    master = current_app.secret_key
    context = f"joju:webhook:v1:{purpose}:{oid}".encode()
    return hmac.digest(master.encode() if isinstance(master, str) else master, context, "sha256")


def seal(endpoint, url):
    """Treat the complete URL as a credential too. Receivers often embed secrets in paths."""
    key = _key(endpoint.organization_id, "vault")
    secret = webhook_transport.new_secret()
    endpoint.url_digest = hmac.digest(_key(endpoint.organization_id, "url"), url.encode(), "sha256").hex()
    endpoint.credential = Fernet(base64.urlsafe_b64encode(key)).encrypt(json.dumps([url, secret]).encode()).decode()
    return secret


def unseal(endpoint):
    cipher = Fernet(base64.urlsafe_b64encode(_key(endpoint.organization_id, "vault")))
    return json.loads(cipher.decrypt(endpoint.credential))


def _ready():
    return db.select(Attempt.id).join(Endpoint, and_(
        Endpoint.id == Attempt.endpoint_id, Endpoint.organization_id == Attempt.organization_id
    )).where(
        or_(Endpoint.active.is_(True), Attempt.event_type == TEST),
        owner_authorized(),
        ~exists().where(AutomationSettings.organization_id == Attempt.organization_id,
                        AutomationSettings.paused.is_(True)),
    )


def _claim():
    now = utcnow()
    candidate = _ready().where(Attempt.next_at <= now, Attempt.created_at >= now - KEEP).order_by(
        Attempt.next_at, Attempt.id
    ).limit(1).with_for_update(of=Attempt, skip_locked=True)
    key = db.session.scalar(candidate)
    if key is None:
        db.session.rollback()
        return None
    # The conditional write also protects local SQLite where FOR UPDATE has no effect.
    token = uuid4().hex
    updated = Attempt.query.filter(Attempt.id == key, Attempt.next_at <= now).update(
        dict(claim=token, next_at=now + LEASE, status="sending"), synchronize_session=False)
    db.session.commit()
    return (key, token) if updated else None


def _send(key, token):
    # Recheck the current owner, activation and automation policy immediately before delivery.
    ready = _ready().where(Attempt.id == key, Attempt.claim == token)
    row = db.session.execute(ready.add_columns(
        Endpoint.credential, Endpoint.organization_id, Attempt.event_id, Attempt.payload, Attempt.attempts,
    )).one_or_none()
    db.session.rollback()  # Never hold a connection during DNS, TLS or receiver processing.
    if row is None:
        return
    code = None
    try:
        url, secret = unseal(row)
        code = webhook_transport.post(url, secret, row.event_id, row.payload.encode("utf-8"))
    except (HTTPException, OSError, ValueError, InvalidToken):
        # Never persist URLs, response bodies or provider exceptions.
        pass

    now = utcnow()
    accepted = code is not None and 200 <= code < 300
    attempts = row.attempts + 1
    state = "delivered" if accepted else "failed"
    next_at = None
    if not accepted and attempts <= len(BACKOFF_MINUTES):
        state = "pending"
        next_at = now + timedelta(minutes=BACKOFF_MINUTES[attempts - 1])
    # A revoked endpoint, replaced signing key or expired lease invalidates this result.
    if accepted:
        test = Attempt.query.filter_by(id=key, claim=token, event_type=TEST).with_entities(Attempt.endpoint_id).first()
        if test:
            Endpoint.query.filter_by(id=test.endpoint_id, organization_id=row.organization_id,
                                     credential=row.credential, active=False).update(
                dict(active=True, version=Endpoint.version + 1), synchronize_session=False)
    Attempt.query.filter_by(id=key, claim=token, organization_id=row.organization_id).update(
        dict(claim=None, status=state, attempts=attempts, next_at=next_at, last_code=code,
             delivered_at=now if accepted else None), synchronize_session=False)
    db.session.commit()


def dispatch(limit=20):
    if blocked():
        return 0
    count = 0
    for _ in range(limit):
        claim = _claim()
        if claim is None:
            break
        _send(*claim)
        count += 1
    return count


def purge():
    Attempt.query.filter(Attempt.created_at < utcnow() - KEEP).delete(synchronize_session=False)
