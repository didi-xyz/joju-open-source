from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from flask_wtf.csrf import generate_csrf
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from .access import audit
from .extensions import db, limiter, login_manager
from .i18n import country_options, request_language, translate
from .models import AuditEvent, EmailChallenge, Invoice, Membership, OIDCIdentity, User, utc_timestamp, utcnow
from .presence import record_action
from . import agreements, verification
from .regions import visitor_country
from .services import new_business
from .suspension import locked_account, valid_account
from .validation import business_country, email, text

bp = Blueprint("auth", __name__)
bp.add_url_rule("/review-terms", view_func=agreements.review_terms, methods=["GET", "POST"])
bp.add_app_template_global(country_options)
bp.add_app_template_global(visitor_country)
DEMO_EMAIL = "demo@joju.test"
DEMO_PASSWORD = "JojuDemo!2026"
DEMO_CREDENTIALS = {
    DEMO_EMAIL: DEMO_PASSWORD,
    "demo@folio.test": "FolioDemo!2026",  # Existing, development-only seed.
}
DEMO_INVOICE = "INV-1048"
_DUMMY = generate_password_hash("unused invalid account", method="scrypt")


CLOSED_DOMAIN = "@closed.joju.invalid"


def reserved_address(address):
    return address.lower() in DEMO_CREDENTIALS or address.lower().endswith(("@demo.joju.invalid", CLOSED_DOMAIN))


def _demo_account():
    """Authenticate only the original seeded owner and that specific workspace.

    A user could already have registered the new demo address before the rename.
    Both seed generations created the same invoice and corresponding audit event.
    """
    candidates = User.query.filter(User.email.in_(DEMO_CREDENTIALS.keys())).order_by(
        (User.email == DEMO_EMAIL).desc()
    )
    for user in candidates:
        if not user.check_password(DEMO_CREDENTIALS[user.email]):
            continue
        member = (
            Membership.query
            .join(Invoice, Invoice.organization_id == Membership.organization_id)
            .join(AuditEvent, AuditEvent.invoice_id == Invoice.id)
            .filter(
                Membership.user_id == user.id, Membership.role == "owner",
                Invoice.number == DEMO_INVOICE,
                AuditEvent.organization_id == Membership.organization_id,
                AuditEvent.action == "created", AuditEvent.actor_id == user.id,
            ).first()
        )
        if member:
            return user, member
    return None, None


@login_manager.user_loader
def load_user(user_id):
    # Never silently fall back to a different company when access is revoked.
    # A later invitation also must not reactivate a previous session.
    from .invitations import BookkeeperInvitation

    if session.get("demo_token"):
        from .demo import load_demo_user
        return load_demo_user(user_id)
    user_id = int(user_id)
    oid = session.get("organization_id")
    # A person whose last invitation expired or was removed can still
    # download their profile and close their login. No workspace is selected.
    account_only = not oid and session.get("account_only")
    if account_only and request.blueprint != "account" and request.endpoint != "auth.logout":
        return None
    member = db.session.get(Membership, (user_id, oid)) if oid else None
    invitation_id = session.get("invitation_id")
    if (not member and not account_only) or (invitation_id and not BookkeeperInvitation.query.filter_by(
        id=invitation_id, organization_id=oid, accepted_by=user_id, revoked_at=None,
    ).first()):
        session.clear()
        return None
    if member:
        g.membership = member
    # Hold a shared lock for grant creation and workspace switches. Suspension
    # can then revoke every credential issued before it obtains the user lock.
    grant_write = (request.blueprint in {"invitations", "integrations"}
                   and request.method in {"POST", "PUT", "DELETE", "PATCH"})
    user = locked_account(id=user_id) if grant_write else db.session.get(User, user_id, populate_existing=True)
    # SQLite can recycle both IDs on a delete followed by a registration.
    # Older SQLite sessions have no creation stamp and must sign in once.
    check_instance = db.engine.dialect.name == "sqlite" or "login_instance" in session
    if (not valid_account(user, session.get("auth_version", 0))
            or (check_instance and session.get("login_instance") != utc_timestamp(user.created_at).isoformat())
            or not user.email_verified_at or user.email.endswith("@demo.joju.invalid")
            or (current_app.config["PRODUCTION"] and
                (not session.get("verified_login") or reserved_address(user.email)))):
        session.clear()
        g.pop("membership", None)
        return None
    return user


def _sign_in(user, oid, action):
    # Switches and invitation acceptance rotate CSRF, invalidating forms from
    # other tabs before a stale request can write into the selected company.
    from .invitations import BookkeeperInvitation

    if user.disabled_at is not None or not user.email_verified_at:
        raise ValueError("Please verify your email address.")
    session.clear()
    g.pop("membership", None)
    # Set the new session's token before concurrent requests can mint different values.
    g.pop("csrf_token", None)
    generate_csrf()
    login_user(user)
    session["verified_login"] = True
    session["auth_version"] = user.auth_version
    session["login_instance"] = utc_timestamp(user.created_at).isoformat()
    if oid is None:
        session["account_only"] = True
        return
    session["organization_id"] = oid
    session.permanent = True
    member = db.session.get(Membership, (user.id, oid))
    if member:
        invite = BookkeeperInvitation.query.filter_by(
            accepted_by=user.id, organization_id=oid, revoked_at=None,
        ).first()
        if invite:
            session["invitation_id"] = invite.id
    audit(action)
    db.session.commit()
    # Only cache during sign-in, never rotate cookie state on API or asset reads.
    if agreements.approved() and agreements.current_agreement():
        session["legal_edition"] = agreements.edition()


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect("/")
    if request.method == "POST":
        member = None
        if current_app.config["DEMO_MODE"] and not current_app.config["PRODUCTION"] and request.form.get("demo") == "1":
            user, member = _demo_account()
            if member and not user.email_verified_at:
                # Older local seed databases predate the verification column.
                user.email_verified_at = utcnow()
        else:
            address = request.form.get("email", "").strip().lower()
            user = locked_account(email=address)
            password = request.form.get("password", "")
            if (not user or user.disabled_at is not None or not user.password_hash
                    or len(password) > 256 or address.endswith("@demo.joju.invalid")
                    or (current_app.config["PRODUCTION"] and address in DEMO_CREDENTIALS)):
                check_password_hash(_DUMMY, password[:256])
            elif user.check_password(password):
                member = Membership.query.filter_by(user_id=user.id).order_by(
                    (Membership.role == "owner").desc(), Membership.organization_id,
                ).first()
                if not member and user.email_verified_at:
                    _sign_in(user, None, "signed_in")
                    return redirect("/account")
        if member and user.disabled_at is None:
            if not user.email_verified_at:
                return verification.begin(user.email, {"action": "login", "user_id": user.id,
                                                       "auth_version": user.auth_version})
            _sign_in(user, member.organization_id, "signed_in")
            return redirect("/")
        flash("Incorrect email address or password.", "error")
        return render_template("login.html"), 401
    return render_template("login.html")


@bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def forgot_password():
    if current_user.is_authenticated:
        return redirect("/")
    if request.method == "POST":
        language = request_language()
        try:
            address = email(request.form.get("email")).lower()
        except ValueError:
            flash(translate(language, "Enter a valid email address.", "Gib eine gültige E-Mail-Adresse ein.",
                            "Saisissez une adresse e-mail valide.", "Inserisci un indirizzo email valido."), "error")
            return render_template("reset_password.html", confirm=False), 422
        verification.start_reset(address, language)
        return redirect(url_for("auth.reset_password", lang=language), code=303)
    return render_template("reset_password.html", confirm=False)


def _replace_password(proof, password):
    address, payload = proof
    if payload.get("action") != "reset" or reserved_address(address):
        return False
    # The version check makes two competing resets mutually exclusive, even
    # with distinct codes. Never set a password on a provider-only account.
    result = db.session.execute(update(User).where(
        User.id == payload["user_id"], User.email == address, User.auth_version == payload["auth_version"],
        User.disabled_at.is_(None), User.email_verified_at.is_not(None), User.password_hash != "",
    ).values(password_hash=generate_password_hash(password, method="scrypt"),
             auth_version=User.auth_version + 1, auth_changed_at=utcnow()))
    if not result.rowcount:
        db.session.rollback()
        return False
    db.session.execute(delete(EmailChallenge).where(EmailChallenge.email == address))
    db.session.commit()
    session.clear()
    return True


@bp.route("/reset-password", methods=["GET", "POST"])
@limiter.limit("20 per minute", methods=["POST"])
def reset_password():
    if current_user.is_authenticated:
        return redirect("/")
    language = request_language()
    if request.method == "POST":
        password = request.form.get("password", "")
        if not 10 <= len(password) <= 256:
            flash(translate(language, "Use 10 to 256 characters.", "Verwende 10 bis 256 Zeichen.",
                            "Utilisez entre 10 et 256 caractères.", "Usa da 10 a 256 caratteri."), "error")
        elif password != request.form.get("confirm_password"):
            flash(translate(language, "The passwords don’t match.", "Die Passwörter stimmen nicht überein.",
                            "Les mots de passe ne correspondent pas.", "Le password non coincidono."), "error")
        else:
            proof = verification.consume(request.form.get("code", ""), reset=True)
            if proof and _replace_password(proof, password):
                verification.notify_password_changed(proof[0], language)
                flash(translate(language, "Password changed. Sign in with your new password.",
                      "Passwort geändert. Melde dich mit deinem neuen Passwort an.",
                      "Mot de passe modifié. Connectez-vous avec votre nouveau mot de passe.",
                      "Password modificata. Accedi con la nuova password."), "success")
                return redirect(url_for("auth.login", lang=language), code=303)
            flash(translate(language, "Incorrect or expired code.", "Falscher oder abgelaufener Code.",
                            "Code incorrect ou expiré.", "Codice errato o scaduto."), "error")
        return render_template("reset_password.html", confirm=True), 422
    return render_template("reset_password.html", confirm=True)


@bp.route("/register", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def register():
    if current_user.is_authenticated:
        return redirect("/")
    if request.method == "POST":
        try:
            name = text(request.form.get("name"), "name", required=True)
            company = text(request.form.get("company"), "company", required=True)
            country = business_country(request.form.get("country", "CH"))
            address = email(request.form.get("email")).lower()
            password = request.form.get("password", "")
            if not 10 <= len(password) <= 256:
                raise ValueError("Use a password between 10 and 256 characters.")
            if reserved_address(address):
                raise ValueError("Please use a different email address.")
            if User.query.filter_by(email=address).first():
                raise ValueError("That email address is already registered.")
            return verification.begin(address, {
                "action": "register", "acceptance": agreements.proof(request.form), "name": name, "company": company, "country": country,
                "language": request_language(), "password_hash": generate_password_hash(password, method="scrypt"),
            })
        except IntegrityError:
            db.session.rollback()
            flash("That email address is already registered.", "error")
        except ValueError as error:
            flash(str(error), "error")
        return render_template("register.html"), 422
    return render_template("register.html")


def _complete_registration(name, company, address, password_hash, language, identity, country, decision):
    user, oid = new_business(name, company, address, None, language=language,
                             password_hash=password_hash, country=country)
    agreements.record(user, decision)
    if identity:
        db.session.add(OIDCIdentity(user_id=user.id, **identity))
        db.session.flush()
    _sign_in(user, oid, "registered")
    record_action("signup")
    session["new_workspace"] = oid
    return redirect("/settings")


def begin_oidc_registration(name, company, address, identity, country, decision):
    return verification.begin(address, {
        "action": "register", "acceptance": decision, "name": name, "company": company, "language": request_language(),
        "identity": identity, "password_hash": "", "country": country,
    })


def finish_oidc_registration(name, company, address, identity, country, decision):
    return _complete_registration(name, company, address, "", request_language(), identity, country, decision)


def begin_oidc_link(user, identity):
    if not user.email_verified_at:
        flash(translate(request_language(),
            "Sign in with your password once to verify this existing account.",
            "Melde dich einmal mit deinem Passwort an, um das bestehende Konto zu bestätigen.",
            "Connectez-vous une fois avec votre mot de passe pour confirmer ce compte.",
            "Accedi una volta con la password per verificare questo account."), "error")
        return redirect(url_for("auth.login", lang=request_language()))
    return verification.begin(user.email, {"action": "link", "identity": identity, "user_id": user.id,
                                           "auth_version": user.auth_version})


def _finish_proof(address, payload):
    if reserved_address(address):
        return None
    action = payload["action"]
    identity = payload.get("identity")
    if identity:
        from .oidc import enabled_providers
        if identity["provider"] not in enabled_providers():
            return None
    if action == "register":
        if not agreements.valid(payload.get("acceptance")) or User.query.filter_by(email=address).first():
            return None
        return _complete_registration(payload["name"], payload["company"], address,
                                      payload["password_hash"], payload["language"], identity,
                                      payload.get("country", "CH"), payload["acceptance"])
    if action == "invitation":
        from .invitations import finish_verified_invite
        return finish_verified_invite(address, payload)
    user = User.query.filter_by(id=payload["user_id"], email=address).populate_existing().with_for_update().first()
    if not valid_account(user, payload.get("auth_version", 0)):
        return None
    member = Membership.query.filter_by(user_id=user.id).order_by(
        (Membership.role == "owner").desc(), Membership.organization_id).first()
    if not member:
        return None
    if action == "link" and user.email_verified_at:
        db.session.add(OIDCIdentity(user_id=user.id, **identity))
        db.session.flush()
    elif action == "login":
        user.email_verified_at = utcnow()
    else:
        return None
    _sign_in(user, member.organization_id, "identity_linked" if action == "link" else "signed_in")
    return redirect("/")


@bp.route("/verify-email", methods=["GET", "POST"])
@limiter.limit("20 per minute", methods=["POST"])
def verify_email():
    if current_user.is_authenticated:
        return redirect("/")
    language = request_language()
    if request.method == "POST":
        proof = verification.consume(request.form.get("code", ""))
        if proof:
            try:
                result = _finish_proof(*proof)
                if result is not None:
                    return result
            except IntegrityError:
                db.session.rollback()
            flash(translate(language, "This request has changed. Please sign in again.",
                "Die Anfrage hat sich geändert. Bitte melde dich erneut an.",
                "Cette demande a changé. Reconnectez-vous.",
                "La richiesta è cambiata. Accedi di nuovo."), "error")
            return redirect(url_for("auth.login", lang=language))
        flash(translate(language, "Incorrect or expired code.", "Falscher oder abgelaufener Code.",
                        "Code incorrect ou expiré.", "Codice errato o scaduto."), "error")
    row = verification.pending()
    return render_template("verify_email.html", challenge=row), 422 if request.method == "POST" else 200


@bp.post("/verify-email/resend")
@limiter.limit("5 per hour")
def resend_email():
    if current_user.is_authenticated:
        return redirect("/")
    language = request_language()
    if not verification.resend():
        flash(translate(language, "Wait one minute before requesting another code.",
                        "Bitte warte eine Minute, bevor du einen neuen Code anforderst.",
                        "Attendez une minute avant de demander un nouveau code.",
                        "Attendi un minuto prima di richiedere un nuovo codice."), "error")
    return redirect(url_for("auth.verify_email", lang=language))


@bp.post("/logout")
@login_required
def logout():
    if not session.get("account_only"):
        audit("signed_out")
        db.session.commit()
    logout_user()
    session.clear()
    return redirect("/login")
