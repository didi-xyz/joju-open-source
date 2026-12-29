"""Owner-managed event subscriptions. Signing material is displayed only once."""

import click
from cryptography.fernet import InvalidToken
from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import webhook_transport
from .access import audit, org_id, require_write, scoped
from .auth import reserved_address
from .automations import automations_paused
from .extensions import db, limiter
from .models import Organization, utc_timestamp, utcnow
from .validation import integer
from .webhook_dispatch import KEEP, dispatch, purge, seal, unseal
from .webhook_events import (
    EVENTS,
    GROUPS,
    TEST,
    Attempt,
    Endpoint,
    blocked,
    envelope,
    owner_authorized,
)

bp = Blueprint("webhooks", __name__)
LIMIT = 10


def _chosen(values):
    if (not isinstance(values, list) or not values or any(not isinstance(item, str) for item in values)
            or len(set(values)) != len(values) or set(values) - EVENTS):
        raise ValueError("Choose valid webhook events.")
    return sorted(values)


def create_endpoint(url, events):
    oid = org_id()
    events = _chosen(events)
    if not isinstance(url, str):
        raise ValueError("Provide a public HTTPS URL.")
    host, path, _ = webhook_transport.target(url)
    hook = Endpoint(organization_id=oid, created_by=current_user.id,
                    api_key_id=g.get("integration_key_id"), host=host, events=events)
    secret = seal(hook, f"https://{host}{path}")
    db.session.execute(db.select(Organization.id).where(Organization.id == oid).with_for_update())
    if scoped(Endpoint).count() >= LIMIT or scoped(Endpoint).filter_by(url_digest=hook.url_digest).first():
        return None, None, "duplicate"
    db.session.add(hook)
    db.session.flush()
    return hook, secret, None


def change_endpoint(action, endpoint_id, version, *, events=None, attempt_id=None):
    hook = scoped(Endpoint).filter_by(id=integer(endpoint_id, "endpoint", 1)).with_for_update().first_or_404()
    if hook.version != integer(version, "version", 1):
        abort(409, "Refresh webhook settings before changing this endpoint.")
    if action != "delete" and not scoped(Endpoint).filter(Endpoint.id == hook.id, owner_authorized()).first():
        # Rotating a secret must not restore a former administrator's hidden destination.
        abort(409, "Remove the endpoint and add a new one.")
    attempts = scoped(Attempt).filter_by(endpoint_id=hook.id)
    secret = None
    if action == "delete":
        db.session.delete(hook)
    elif action == "rotate":
        url, _ = unseal(hook)
        secret = seal(hook, url)
        hook.active = False
        hook.version += 1
        attempts.filter_by(event_type=TEST).delete(synchronize_session=False)
    elif action == "events":
        hook.events = _chosen(events)
        hook.version += 1
        # A removed subscription must also stop queued retries.
        attempts.filter(Attempt.next_at.is_not(None), ~Attempt.event_type.in_([TEST, *hook.events])).delete(
            synchronize_session=False)
    elif action in ("test", "retry", "replay"):
        if automations_paused(org_id()):
            abort(409, "Check the pause setting and endpoint owner.")
        if action == "test":
            if attempts.filter(Attempt.event_type == TEST, Attempt.next_at.is_not(None)).first():
                return None, None, "pending"
            db.session.add(Attempt(endpoint_id=hook.id, **envelope(org_id(), TEST, {})))
        else:
            statuses = ("failed",) if action == "retry" else ("failed", "delivered")
            item = attempts.filter_by(id=integer(attempt_id, "attempt", 1)).filter(
                Attempt.created_at >= utcnow() - KEEP, Attempt.status.in_(statuses)).with_for_update().first_or_404()
            if item.event_type != TEST and (not hook.active or item.event_type not in hook.events):
                abort(409)
            item.replays += 1
            if action == "replay":
                hook.version += 1
            item.attempts, item.next_at, item.status, item.last_code = 0, utcnow(), "pending", None
            item.delivered_at, item.claim = None, None
    else:
        abort(422)
    return hook, secret, None


@bp.route("/settings/webhooks", methods=["GET", "POST"])
@login_required
@limiter.limit("10 per minute", methods=["POST"])
def settings():
    require_write(owner=True)
    if blocked() or reserved_address(current_user.email) or not current_user.email_verified_at:
        abort(403)
    oid = org_id()
    secret = problem = secret_for = None
    if request.method == "POST":
        if request.args.get("workspace") != str(oid):
            abort(409)
        action = request.form.get("action")
        try:
            events = request.form.getlist("event")
            if action == "create":
                hook, secret, problem = create_endpoint(request.form.get("url", "").strip(), events)
            else:
                hook, secret, problem = change_endpoint(action, request.form.get("endpoint"), request.form.get("version"),
                                                        events=events, attempt_id=request.form.get("attempt"))
        except (ValueError, InvalidToken, OSError):
            problem = "invalid"
        if problem:
            db.session.rollback()
        else:
            audit("webhook_" + action, details={"endpoint_id": hook.id})
            secret_for = hook.id
            db.session.commit()
            if not secret:
                return redirect(url_for("webhooks.settings", workspace=oid, done=action), code=303)

    endpoints = scoped(Endpoint).order_by(Endpoint.id.desc()).all()
    eligible = {i for i, in scoped(Endpoint).filter(owner_authorized()).with_entities(Endpoint.id)}
    history = scoped(Attempt).order_by(Attempt.id.desc()).limit(30).all()
    page = render_template(
        "webhooks.html", oid=oid, groups=GROUPS, endpoints=endpoints, history=history,
        owners=eligible, problem=problem, secret=secret, secret_for=secret_for, limit=LIMIT,
        endpoint_map={hook.id: hook for hook in endpoints}, paused=automations_paused(oid),
        stamp=lambda dt: utc_timestamp(dt).strftime("%Y-%m-%d %H:%M UTC"),
    )
    return page, 422 if problem else 200, {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


@bp.cli.command("dispatch")
@click.option("--limit", type=click.IntRange(1, 1000), default=20)
def dispatch_cli(limit):
    """Deliver due webhook events once and discard expired history."""
    purge()
    db.session.commit()
    click.echo(f"Processed {dispatch(limit)} webhook jobs.")
