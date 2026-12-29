"""Company invitations, scoped staff grants and revocable administrator access."""

import hashlib
import re
import secrets
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage
from urllib.parse import urlsplit

from flask import Blueprint, current_app, jsonify, redirect, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import Index, and_, or_, update
from werkzeug.security import generate_password_hash

from .access import MODULES, audit, landing_url, org_id, require_write, scoped
from . import agreements
from .auth import _sign_in, reserved_address
from . import verification
from .extensions import db, limiter
from .i18n import LANGUAGES, format_date, request_language, translate
from .integrations import ApiKey
from .models import Membership, Organization, TenantRecord, User, utc_timestamp, utcnow
from .projects import close_staff_timer
from .services import get_profile
from .suspension import locked_account, valid_account
from .validation import email, object_data, text

bp = Blueprint("invitations", __name__)
LIFETIME = timedelta(days=7)
ROLES = {
    "viewer": ("Bookkeeper", "Buchhaltung", "Comptable", "Contabile"),
    "editor": ("Staff member", "Mitarbeiter", "Collaborateur", "Collaboratore"),
    "owner": ("Administrator", "Administrator", "Administrateur", "Amministratore"),
}


class BookkeeperInvitation(TenantRecord, db.Model):
    __tablename__ = "bookkeeper_invitations"
    email = db.Column(db.String(254), nullable=False)
    role = db.Column(db.String(16), nullable=False, default="viewer", server_default="viewer")
    permissions = db.Column(db.JSON, nullable=False, default=list, server_default="[]")
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    created_by = db.Column(db.ForeignKey("users.id"), nullable=False)
    accepted_by = db.Column(db.ForeignKey("users.id"))
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    accepted_at = db.Column(db.DateTime(timezone=True))
    revoked_at = db.Column(db.DateTime(timezone=True))
    __table_args__ = (
        Index("uq_active_bookkeeper_email", "organization_id", "email", unique=True,
              sqlite_where=db.text("revoked_at IS NULL"), postgresql_where=db.text("revoked_at IS NULL")),
        Index(None, "accepted_by", "organization_id"),
    )


def _language():
    lang = request.headers.get("X-UI-Language")
    return lang if lang in LANGUAGES else request_language()


def _error(status, en, de, fr, it):
    return jsonify(error=translate(_language(), en, de, fr, it)), status


def _grant(data):
    """Use only explicitly selected modules. Empty editor grants must never mean full access."""
    role, selected = data.get("role", "viewer"), data.get("permissions", [])
    if (not isinstance(role, str) or role not in ROLES or not isinstance(selected, list)
            or any(not isinstance(k, str) or k not in MODULES for k in selected)
            or len(selected) != len(set(selected)) or bool(selected) != (role == "editor")
            or "payroll" in selected and get_profile().get("country") != "CH"):
        return None
    return role, [key for key in MODULES if key in selected]


def _invalid_grant():
    return _error(422,
        "Choose an access level. For staff, select at least one area.",
        "Wähle eine Rolle. Wähle für Mitarbeitende mindestens einen Bereich.",
        "Choisissez un rôle et, pour le personnel, au moins une rubrique.",
        "Scegli un ruolo e, per il personale, almeno una sezione.")


def _access_text(role, permissions, language):
    if role == "viewer":
        return translate(language,
            "You can view and export records for all years. Access is read-only.",
            "Du kannst Daten aller Jahre ansehen und exportieren. Du hast nur Lesezugriff.",
            "Vous pouvez consulter et exporter les données de toutes les années en lecture seule.",
            "Puoi consultare ed esportare in sola lettura i dati di tutti gli anni.")
    if role == "owner":
        return translate(language,
            "You have full administrator access, including company settings, API keys and team access.",
            "Du hast vollen Administratorzugriff auf Firmeneinstellungen, API-Schlüssel und Teamzugriff.",
            "Vous avez tous les droits d’administration, y compris sur les paramètres, les clés API et les accès de l’équipe.",
            "Hai accesso amministrativo completo, incluse le impostazioni aziendali, le chiavi API e gli accessi del team.")
    areas = ", ".join(translate(language, *MODULES[k]) for k in permissions)
    return translate(language,
        "Your access covers {areas}.",
        "Dein Zugriff umfasst {areas}.",
        "Votre accès couvre les rubriques {areas}.",
        "Hai accesso alle sezioni {areas}.").format(areas=areas)


def _unavailable():
    return _error(410,
        "This invitation has expired or is no longer available. Ask the owner for a new link.",
        "Diese Einladung ist nicht mehr gültig. Bitte den Kontoinhaber um einen neuen Link.",
        "Cette invitation n’est plus valide. Demandez un nouveau lien au titulaire du compte.",
        "L’invito non è più valido. Chiedi al titolare un nuovo link.")


def _hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _available_parties():
    return ~User.query.filter(
        User.disabled_at.is_not(None),
        or_(User.id == BookkeeperInvitation.created_by, User.email == BookkeeperInvitation.email),
    ).exists()


def _pending(data):
    token = data.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    return BookkeeperInvitation.query.filter_by(
        token_hash=_hash(token), revoked_at=None, accepted_at=None,
    ).filter(BookkeeperInvitation.expires_at > utcnow(), _available_parties()).first()


def _invitation_url(token, language):
    # Fragments stay out of HTTP request paths, proxy logs and Referer headers.
    # Use the configured origin for outbound messages, never an arbitrary Host.
    base = current_app.config.get("PUBLIC_URL", "").rstrip("/")
    if not base and urlsplit(request.url_root).hostname in {"localhost", "127.0.0.1", "::1"}:
        base = request.url_root.rstrip("/")
    return f"{base}/invite?lang={language}#{token}"


def _deliver(address, company, language, link, role, permissions):
    config = current_app.config
    if not config.get("SMTP_HOST") or not config.get("SMTP_FROM"):
        return "disabled"
    local_mail = config.get("SMTP_HOST") in {"localhost", "127.0.0.1", "::1"}
    if link.startswith("/") or (not link.startswith("https://") and not local_mail):
        return "local"
    if config.get("SMTP_USERNAME") and not (config["SMTP_SSL"] or config["SMTP_STARTTLS"]):
        return "failed"
    subject = translate(language, "Team invitation", "Einladung zum Team",
                        "Invitation à rejoindre l’équipe", "Invito a unirti al team")
    info = _access_text(role, permissions, language)
    expires = translate(language, "This invitation expires in seven days.", "Diese Einladung gilt sieben Tage.",
                        "Cette invitation expire dans sept jours.", "L’invito scade tra sette giorni.")
    message = EmailMessage()
    message["From"] = config["SMTP_FROM"]
    message["To"] = address
    message["Subject"] = f"joju · {subject} · {' '.join(company.split())}"
    message.set_content(f"{company}\n\n{translate(language, *ROLES[role])}\n{info}\n\n{expires}\n{link}\n\njoju")
    try:
        context = ssl.create_default_context()
        host, port = config["SMTP_HOST"], config["SMTP_PORT"]
        smtp = smtplib.SMTP_SSL(host, port, timeout=15, context=context) if config["SMTP_SSL"] else (
            smtplib.SMTP(host, port, timeout=15)
        )
        with smtp as connection:
            if config["SMTP_STARTTLS"] and not config["SMTP_SSL"]:
                connection.starttls(context=context)
            if config.get("SMTP_USERNAME"):
                connection.login(config["SMTP_USERNAME"], config["SMTP_PASSWORD"])
            connection.send_message(message)
    except (OSError, ValueError, UnicodeError):
        return "failed"
    return "sent"


def _members():
    profile = get_profile()
    now = utcnow()
    invites = scoped(BookkeeperInvitation).filter_by(revoked_at=None).order_by(
        BookkeeperInvitation.created_at.desc())
    return [{
        "id": row.id, "email": row.email, "role": row.role, "permissions": row.permissions,
        "areas": ", ".join(translate(profile["language"], *MODULES[key]) for key in row.permissions),
        "self": row.accepted_by == current_user.id,
        "state": "active" if row.accepted_at else (
            "expired" if utc_timestamp(row.expires_at) <= now else "pending"),
        "date": format_date(row.accepted_at or row.expires_at, profile["date_format"]),
    } for row in invites]


def _grant_join():
    return and_(BookkeeperInvitation.accepted_by == Membership.user_id,
                BookkeeperInvitation.organization_id == Membership.organization_id,
                BookkeeperInvitation.revoked_at.is_(None))


@bp.get("/settings/access")
@login_required
def access():
    require_write(owner=True)
    # Founding owners have no invitation. There is intentionally no grant ID
    # or write endpoint that could change or remove their membership.
    owners = db.session.query(User).join(Membership).outerjoin(
        BookkeeperInvitation, _grant_join(),
    ).filter(Membership.organization_id == org_id(), Membership.role == "owner",
             BookkeeperInvitation.id.is_(None)).all()
    return render_template("invitations/access.html", owners=owners, members=_members(),
                           roles=ROLES, modules=MODULES)


def _send(invite, status):
    """A pending grant change replaces the secret before any new rights apply."""
    token = secrets.token_urlsafe(32)
    invite.token_hash = _hash(token)
    invite.expires_at = utcnow() + LIFETIME
    invite.created_by = current_user.id
    db.session.flush()
    details = {"invitation_id": invite.id, "email": invite.email,
               "role": invite.role, "permissions": invite.permissions}
    audit("bookkeeper_invited" if invite.role == "viewer" else "team_invited", details=details)
    profile = get_profile()
    db.session.commit()
    link = _invitation_url(token, profile["language"])
    delivery = _deliver(details["email"], profile["name"], profile["language"], link,
                        details["role"], details["permissions"])
    return jsonify(delivery=delivery, link=None if delivery == "sent" else link,
                   members=_members()), status


@bp.post("/settings/access")
@login_required
@limiter.limit("15 per hour")
def create():
    require_write(owner=True)
    data = object_data(request.get_json())
    grant = _grant(data)
    if not grant:
        return _invalid_grant()
    try:
        address = email(data.get("email")).lower()
    except ValueError:
        return _error(422, "Enter a valid email address.", "Gib eine gültige E-Mail-Adresse ein.",
                      "Saisissez une adresse e-mail valide.", "Inserisci un indirizzo e-mail valido.")
    recipient = locked_account(email=address)
    if (reserved_address(address) or (recipient and (
            recipient.disabled_at is not None or db.session.get(Membership, (recipient.id, org_id()))))):
        return _error(409, "This address cannot be invited or already has access.",
                      "Diese Adresse kann nicht eingeladen werden oder hat bereits Zugriff.",
                      "Cette adresse ne peut pas être invitée ou dispose déjà d’un accès.",
                      "Questo indirizzo non può essere invitato o ha già accesso.")
    # Supersede any older unused link. An accepted invitation is never replaced.
    scoped(BookkeeperInvitation).filter_by(
        email=address, accepted_at=None, revoked_at=None,
    ).update({"revoked_at": utcnow()})
    invite = BookkeeperInvitation(
        organization_id=org_id(), email=address, role=grant[0], permissions=grant[1],
    )
    db.session.add(invite)
    return _send(invite, 201)


def _managed(invite_id):
    # A first write serializes against concurrent updates and acceptance,
    # including on SQLite where SELECT FOR UPDATE does not lock the row.
    return db.session.scalar(
        update(BookkeeperInvitation)
        .where(BookkeeperInvitation.id == invite_id, BookkeeperInvitation.organization_id == org_id(),
               BookkeeperInvitation.revoked_at.is_(None))
        .values(role=BookkeeperInvitation.role)
        .returning(BookkeeperInvitation)
    )


def _recipient(invite):
    # An administrator may be issuing keys or invitations in another session.
    # Wait for those writes before collecting the credentials to revoke.
    return db.session.get(Membership, (invite.accepted_by, org_id()), with_for_update=True)


def _remove_admin_access(user_id):
    # Demotion must be permanent for credentials issued in this company.
    now = utcnow()
    keys = scoped(ApiKey).filter_by(created_by=user_id, revoked_at=None).update({"revoked_at": now})
    pending = scoped(BookkeeperInvitation).filter_by(
        created_by=user_id, revoked_at=None, accepted_at=None,
    ).update({"revoked_at": now})
    return {"keys_revoked": keys, "pending_revoked": pending}


@bp.post("/settings/access/<int:invite_id>/update")
@login_required
@limiter.limit("60 per hour")
def update_access(invite_id):
    require_write(owner=True)
    data = object_data(request.get_json())
    grant = _grant(data)
    if not grant or "role" not in data or set(data) - {"role", "permissions"}:
        return _invalid_grant()
    invite = _managed(invite_id)
    if not invite or invite.accepted_by == current_user.id:
        return _unavailable()
    previous = invite.role
    invite.role, invite.permissions = grant
    if not invite.accepted_by:
        return _send(invite, 200)
    member = _recipient(invite)
    if not member:
        return _unavailable()
    details = {"invitation_id": invite.id, "previous_role": previous,
               "role": invite.role, "permissions": invite.permissions}
    if member.role == "owner" and invite.role != "owner":
        details.update(_remove_admin_access(invite.accepted_by))
    if invite.role != "owner" and "projects" not in invite.permissions:
        close_staff_timer(invite.accepted_by)
    member.role, member.permissions = grant
    audit("team_access_changed", details=details)
    db.session.commit()
    return jsonify(members=_members())


@bp.post("/settings/access/<int:invite_id>/revoke")
@login_required
def revoke(invite_id):
    require_write(owner=True)
    invite = _managed(invite_id)
    if not invite or invite.accepted_by == current_user.id:
        return _unavailable()
    invite.revoked_at = utcnow()
    details = {"invitation_id": invite.id, "email": invite.email, "role": invite.role}
    if invite.accepted_by:
        member = _recipient(invite)
        if member:
            if member.role == "owner":
                details.update(_remove_admin_access(invite.accepted_by))
            close_staff_timer(invite.accepted_by)
            db.session.delete(member)
    audit("bookkeeper_revoked" if invite.role == "viewer" else "team_revoked", details=details)
    db.session.commit()
    return jsonify(members=_members())


@bp.get("/invite")
def invite():
    return render_template("invitations/accept.html")


@bp.post("/invite/check")
@limiter.limit("40 per minute")
def invite_check():
    invite = _pending(object_data(request.get_json()))
    if not invite:
        return _unavailable()
    if current_user.is_authenticated:
        if current_user.email != invite.email:
            return jsonify(mode="different")
        mode = "confirm"
    else:
        recipient = User.query.filter_by(email=invite.email).first()
        mode = "register" if not recipient else ("login" if recipient.password_hash else "code")
    company = db.session.get(Organization, invite.organization_id)
    language = _language()
    return jsonify(mode=mode, email=invite.email, company=company.name,
                   role=translate(language, *ROLES[invite.role]),
                   access=_access_text(invite.role, invite.permissions, language))


@bp.post("/invite/accept")
@limiter.limit("10 per minute")
def invite_accept():
    data = object_data(request.get_json())
    invite = _pending(data)
    if not invite:
        return _unavailable()
    # The invitation fixes both identity and company. Client-supplied e-mail,
    # role, company IDs and account IDs cannot change the grant.
    if current_user.is_authenticated:
        if current_user.email != invite.email:
            return _error(403, "Sign in with the invited account.", "Melde dich mit dem eingeladenen Konto an.",
                          "Connectez-vous avec le compte invité.", "Accedi con l’account invitato.")
        user = current_user._get_current_object()
    else:
        password = data.get("password")
        user = locked_account(email=invite.email)
        if user and user.disabled_at is not None:
            return _unavailable()
        if user and user.password_hash:
            if not isinstance(password, str) or len(password) > 256 or not user.check_password(password):
                return _error(401, "Incorrect password.", "Falsches Passwort.",
                              "Mot de passe incorrect.", "Password errata.")
        elif not user:
            try:
                name = text(data.get("name"), "name", required=True)
            except ValueError:
                return _error(422, "Enter your name.", "Gib deinen Namen ein.",
                              "Saisissez votre nom.", "Inserisci il tuo nome.")
            if not isinstance(password, str) or not 10 <= len(password) <= 256:
                return _error(422, "Use a password between 10 and 256 characters.",
                              "Verwende ein Passwort mit 10 bis 256 Zeichen.",
                              "Choisissez un mot de passe de 10 à 256 caractères.",
                              "Scegli una password da 10 a 256 caratteri.")
        if not user or not user.email_verified_at or not user.password_hash:
            if reserved_address(invite.email):
                return _unavailable()
            response = verification.begin(invite.email, {
                "acceptance": agreements.proof(data, business=False) if not user else None,
                "action": "invitation", "invite_id": invite.id, "token_hash": invite.token_hash,
                "user_id": user.id if user else None, "name": user.name if user else name,
                "auth_version": user.auth_version if user else None,
                "password_hash": "" if user else generate_password_hash(password, method="scrypt"),
            })
            return jsonify(url=response.location)
    return _accept_verified(invite, user, invite.token_hash)


def finish_verified_invite(address, payload):
    # A manually copied link only proves possession of the link. Require mailbox
    # proof, then lock and recheck the specific grant before creating a user.
    # Lock user before invitation, in the same order as account suspension.
    if payload["user_id"]:
        user = User.query.filter_by(id=payload["user_id"], email=address).populate_existing().with_for_update().first()
        if not valid_account(user, payload.get("auth_version", 0)):
            return None
    invite = BookkeeperInvitation.query.filter_by(id=payload["invite_id"], email=address,
        token_hash=payload["token_hash"], revoked_at=None, accepted_at=None).filter(
        BookkeeperInvitation.expires_at > utcnow(), _available_parties()).with_for_update().first()
    if not invite:
        return None
    if not payload["user_id"]:
        if not agreements.valid(payload.get("acceptance"), business=False) or User.query.filter_by(email=address).first():
            return None
        user = User(name=payload["name"], email=address, password_hash=payload["password_hash"])
        db.session.add(user)
    user.email_verified_at = utcnow()
    db.session.flush()
    if not payload["user_id"]:
        agreements.record(user, payload["acceptance"], business=False)
    return _accept_verified(invite, user, payload["token_hash"], browser=True)


def _accept_verified(invite, user, token_hash, *, browser=False):
    oid = invite.organization_id
    if db.session.get(Membership, (user.id, oid)):
        db.session.rollback()
        return _unavailable()
    now = utcnow()
    claimed = BookkeeperInvitation.query.filter_by(
        id=invite.id, token_hash=token_hash, revoked_at=None, accepted_at=None,
    ).filter(BookkeeperInvitation.expires_at > now, _available_parties()).update({
        "accepted_by": user.id, "accepted_at": now,
    }, synchronize_session=False)
    if not claimed:
        db.session.rollback()
        return _unavailable()
    db.session.add(Membership(user_id=user.id, organization_id=oid,
                              role=invite.role, permissions=invite.permissions))
    db.session.flush()
    _sign_in(user, oid, "bookkeeper_accepted" if invite.role == "viewer" else "team_accepted")
    return redirect(landing_url()) if browser else jsonify(url=landing_url())


@bp.get("/workspaces")
@login_required
def workspaces():
    rows = db.session.query(Organization, Membership.role, BookkeeperInvitation.id).select_from(
        Membership).join(Organization).outerjoin(BookkeeperInvitation, _grant_join()).filter(
        Membership.user_id == current_user.id,
    ).order_by(Organization.name).all()
    workspaces = [(company, "admin" if role == "owner" and grant else role)
                  for company, role, grant in rows]
    return render_template("invitations/workspaces.html", workspaces=workspaces, active=org_id())


@bp.post("/workspaces/<int:organization_id>/switch")
@login_required
def switch(organization_id):
    member = Membership.query.filter_by(user_id=current_user.id, organization_id=organization_id).first_or_404()
    _sign_in(current_user._get_current_object(), member.organization_id, "workspace_switched")
    return redirect(landing_url())
