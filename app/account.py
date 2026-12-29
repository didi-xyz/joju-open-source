"""Personal data controls. These routes never authenticate with an integration key."""

import hashlib
import hmac
import secrets

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, session
from flask_login import current_user, login_required, logout_user
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from . import verification
from .auth import CLOSED_DOMAIN, reserved_address
from .extensions import db, limiter
from .i18n import request_language, translate
from .models import (
    LegacyOperatorEvent, AuditEvent, BankImport, EmailChallenge, Membership, OIDCIdentity,
    Organization, Receipt, User, utc_timestamp, utcnow,
)
from .suspension import valid_account

bp = Blueprint("account", __name__, url_prefix="/account")


def _account_key():
    return str(session.get("_user_id", "anonymous"))


@bp.before_request
@login_required
def personal_login():
    if (g.get("public_demo") or reserved_address(current_user.email) or not current_user.email_verified_at
            or "integration_key_id" in g or request.headers.get("Authorization")):
        abort(403)


def _companies(user_id, *, lock=False):
    from .portability import founding_memberships

    memberships = Membership.query.filter_by(user_id=user_id).order_by(Membership.organization_id)
    if lock:
        memberships = memberships.with_for_update()
    ids = [m.organization_id for m in memberships]
    if session.get("account_only") and ids:
        abort(409)
    companies = Organization.query.filter(Organization.id.in_(ids)).order_by(Organization.id)
    if lock:
        companies = companies.with_for_update()
    companies = companies.all()
    founders = {m.organization_id for m in founding_memberships(user_id)}
    return [o for o in companies if o.id in founders], [o for o in companies if o.id not in founders]


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="joju.close-account.v1")


def _scope(user, owned, joined):
    # Reject confirmations from a different session or a stale company list.
    return [user.id, user.auth_version, utc_timestamp(user.created_at).isoformat(),
            hashlib.sha256(session.get("csrf_token", "").encode()).hexdigest(),
            [[org.id, org.name] for org in owned], [org.id for org in joined]]


def _screen(error=None, *, status=200, sent=False):
    owned, joined = _companies(current_user.id)
    return render_template("account.html", owned=owned, joined=joined, error=error,
                           guest=bool(session.get("account_only")), code_sent=sent,
                           scope=_signer().dumps(_scope(current_user, owned, joined))), status


@bp.get("")
def settings():
    return _screen()


@bp.post("/export")
@limiter.limit("6 per hour", key_func=_account_key)
def export():
    from .portability import export_account

    user_id = current_user.id
    owned, _ = _companies(user_id)
    workspace_ids = [org.id for org in owned]
    db.session.commit()
    return export_account(user_id, workspace_ids)


def _code_handle():
    return hashlib.sha256(session.get("close_proof", "").encode()).hexdigest()


@bp.post("/code")
@limiter.limit("3 per hour", key_func=_account_key)
def send_code():
    # Federated accounts do not have a local password. Keep these proofs
    # separate from login, password recovery and email verification.
    if current_user.password_hash:
        abort(409)
    user_id, address = current_user.id, current_user.email
    language = request_language()
    code = verification._new_code()
    subject = translate(language, "Confirm account deletion", "Kontolöschung bestätigen",
                        "Confirmer la suppression du compte", "Conferma l’eliminazione dell’account")
    notice = translate(language,
        "This code permanently deletes your Joju account and the companies listed on the confirmation screen. "
        "Enter it only if you requested deletion. It expires in 10 minutes. Never share it.",
        "Dieser Code löscht dein Joju-Konto und die aufgeführten Firmen endgültig. Nur verwenden, wenn du die "
        "Löschung angefordert hast. 10 Minuten gültig. Gib den Code nie weiter.",
        "Ce code supprime définitivement votre compte Joju et les entreprises indiquées. Utilisez-le uniquement "
        "si vous avez demandé la suppression. Valable 10 minutes. Ne le partagez jamais.",
        "Questo codice elimina definitivamente il tuo account Joju e le aziende elencate. Usalo solo se hai richiesto "
        "l’eliminazione. Scade tra 10 minuti. Non condividerlo.")
    if not verification._send_message(address, subject, f"{notice}\n\n{code}"):
        return _screen("mail", status=503)
    token = secrets.token_urlsafe(32)
    handle = hashlib.sha256(token.encode()).hexdigest()
    now = utcnow()
    EmailChallenge.query.filter(EmailChallenge.email == address,
        EmailChallenge.payload["action"].as_string() == "close").delete(synchronize_session=False)
    db.session.add(EmailChallenge(id=handle, email=address, sent_at=now,
        payload={"user_id": user_id, "auth_version": current_user.auth_version, "action": "close"},
        attempts=verification.ATTEMPTS, expires_at=now + verification.LIFETIME,
        code_digest=verification._digest(handle, code)))
    db.session.commit()
    session["close_proof"] = token
    return _screen(sent=True)


def _confirmed(user):
    if user.password_hash:
        password = request.form.get("password", "")
        return 0 < len(password) <= 256 and user.check_password(password)
    handle = _code_handle()
    row = EmailChallenge.query.filter_by(id=handle, email=user.email).filter(
        EmailChallenge.attempts > 0, EmailChallenge.expires_at > utcnow()).with_for_update().first()
    if not row or row.payload != {"user_id": user.id, "action": "close", "auth_version": user.auth_version}:
        return False
    code = request.form.get("code", "").strip()
    if not hmac.compare_digest(row.code_digest, verification._digest(handle, code)):
        row.attempts -= 1
        db.session.commit()
        return False
    return True


def _erase_companies(ids):
    if not ids:
        return
    # PostgreSQL and SQLite enforce foreign keys. Delete children first,
    # including original binaries and credential rows. No table-wide flush.
    for table in reversed(db.metadata.sorted_tables):
        if "organization_id" in table.c:
            db.session.execute(table.delete().where(table.c.organization_id.in_(ids)))
    Organization.query.filter(Organization.id.in_(ids)).delete(synchronize_session=False)


def _detach(user):
    """Preserve other firms' books without retaining a former user's login or contact details."""
    from .delivery import FollowUp
    from .integrations import ApiKey
    from .invitations import BookkeeperInvitation as Invitation
    from .mcp_oauth import McpGrant
    from .payroll import GeneratedPayslip, Payslip
    from .projects import TimeEntry, _stop_clock

    uid = user.id
    Membership.query.filter_by(user_id=uid).delete(synchronize_session=False)
    FollowUp.query.filter_by(owner_id=uid).delete(synchronize_session=False)
    Invitation.query.filter(or_(Invitation.accepted_by == uid, Invitation.email == user.email,
        db.and_(Invitation.created_by == uid, Invitation.accepted_at.is_(None)))).delete(synchronize_session=False)
    keys = ApiKey.query.filter_by(created_by=uid)
    McpGrant.query.filter(McpGrant.key_id.in_(keys.with_entities(ApiKey.id))).delete(synchronize_session=False)
    keys.update({ApiKey.revoked_at: utcnow(), ApiKey.recent_activity: None}, synchronize_session=False)
    for entry in TimeEntry.query.filter_by(user_id=uid, seconds=None).with_for_update():
        _stop_clock(entry)
    AuditEvent.query.filter_by(actor_id=uid).update({AuditEvent.actor_id: None}, synchronize_session=False)
    for event in AuditEvent.query.filter(AuditEvent.details["email"].as_string() == user.email):
        event.details = {k: v for k, v in event.details.items() if k != "email"}

    # Posted documents reference a non-null author. A disabled, anonymous
    # author keeps these records usable, even when the last staff login goes away.
    placeholder = None
    for field in (TimeEntry.user_id, Receipt.uploaded_by, BankImport.actor_id, Payslip.created_by,
                  GeneratedPayslip.created_by, Payslip.voided_by, Invitation.created_by, ApiKey.created_by):
        rows = field.class_.query.filter(field == uid)
        if not placeholder and not rows.with_entities(field).first():
            continue
        if not placeholder:
            placeholder = User(name="—", email=secrets.token_hex(16) + CLOSED_DOMAIN,
                               disabled_at=utcnow(), password_hash="")
            db.session.add(placeholder)
            db.session.flush()
        rows.update({field: placeholder.id}, synchronize_session=False)


def _erase(user, ids):
    from .invitations import BookkeeperInvitation as Invitation
    from .trust import ContactRequest

    invites = select(Invitation.id).where(or_(Invitation.organization_id.in_(ids),
                                              Invitation.created_by == user.id))
    EmailChallenge.query.filter(or_(EmailChallenge.email == user.email,
        EmailChallenge.payload["invite_id"].as_integer().in_(invites))).delete(synchronize_session=False)
    ContactRequest.query.filter_by(email=user.email).delete(synchronize_session=False)
    LegacyOperatorEvent.query.filter_by(user_id=user.id).update({LegacyOperatorEvent.user_id: None}, synchronize_session=False)
    OIDCIdentity.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    _erase_companies(ids)
    _detach(user)
    db.session.delete(user)


@bp.post("/close")
@limiter.limit("5 per 10 minutes", key_func=_account_key)
def close():
    if request.form.get("confirm") != "delete":
        return _screen("check", status=422)
    try:
        reviewed = _signer().loads(request.form.get("scope", ""), max_age=1200)
    except BadSignature:
        return _screen("stale", status=409)
    uid = current_user.id
    try:
        query = User.query.filter_by(id=uid)
        if db.engine.dialect.name == "sqlite":
            query.update({User.auth_version: User.auth_version}, synchronize_session=False)
        user = query.populate_existing().with_for_update().one_or_none()
        if not valid_account(user, session.get("auth_version", 0)) or not user.email_verified_at:
            abort(403)
        owned, joined = _companies(uid, lock=True)
        if reviewed != _scope(user, owned, joined):
            db.session.rollback()
            return _screen("stale", status=409)
        if not _confirmed(user):
            db.session.rollback()
            return _screen("proof", status=403)
        _erase(user, [o.id for o in owned])
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return _screen("conflict", status=409)
    logout_user()
    session.clear()
    lang = request_language()
    flash(translate(lang, "Your Joju account was deleted.", "Dein Joju-Konto wurde gelöscht.",
                    "Votre compte Joju a été supprimé.", "Il tuo account Joju è stato eliminato."), "success")
    return redirect("/login?lang=" + lang, code=303)
