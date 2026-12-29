"""Single-owner platform access, separate from every workspace and customer login."""
import base64
import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from functools import wraps
from io import BytesIO

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken
from flask import (Blueprint, abort, current_app, flash, g, make_response, redirect,
                   render_template, request, session, url_for)
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.security import check_password_hash, generate_password_hash

from . import admin_dashboard, trust, verification
from .auth import reserved_address
from .extensions import db, limiter
from .models import AdminEvent, AdminOwner, AdminSetup, User, utc_timestamp, utcnow
from .suspension import set_suspended
from .validation import email

bp = Blueprint("admin", __name__, url_prefix="/admin")
IDLE = timedelta(minutes=15)
ABSOLUTE = timedelta(hours=6)
SETUP_TTL = timedelta(minutes=10)
_METHOD = "scrypt:32768:8:3"
_CODE_ERROR = "That code is incorrect or has expired."
_LOGIN_ERROR = "Sign-in failed. Check your email, password and authenticator code."
_PUBLIC = {"admin.login", "admin.setup", "admin.verify", "admin.enroll"}


def _address():
    return (current_app.config.get("ADMIN_EMAIL") or "").strip().lower()


def is_owner_email(value):
    return bool(_address()) and hmac.compare_digest(_address().encode(), value.strip().lower().encode())


def _digest(purpose, value):
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode()
    return hmac.new(key, f"joju-owner-v1:{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def _owner_digest():
    # A server session-key rotation must never silently change the owner.
    return hashlib.sha256(("joju-owner:" + _address()).encode()).hexdigest()


def _setup_cipher():
    # Only temporary, browser-bound enrollment data depends on the session key.
    key = bytes.fromhex(_digest("mfa-encryption", _owner_digest()))
    return Fernet(base64.urlsafe_b64encode(key))


def _cipher(owner, password):
    # A different KDF salt from the password verifier. A database export alone
    # cannot decrypt the authenticator, even with the app's signing key.
    salt = hashlib.sha256(("joju-totp:" + owner.password_hash).encode()).digest()
    key = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3,
                         maxmem=64 * 1024 * 1024, dklen=32)
    return Fernet(base64.urlsafe_b64encode(key))


def _secret(cipher, encrypted):
    try:
        return cipher.decrypt(encrypted.encode()).decode("ascii")
    except (InvalidToken, UnicodeError):
        abort(503)


def _cookie():
    return "__Host-joju-owner" if current_app.config["SESSION_COOKIE_SECURE"] else "joju-owner"


def _event(action, user_id=None, **details):
    # No mail addresses, IPs, form values, customer content or credential material.
    db.session.add(AdminEvent(action=action, user_id=user_id, details=details))


def _rotate_csrf():
    session.pop("csrf_token", None)
    g.pop("csrf_token", None)


def _current_owner(lock=False):
    query = AdminOwner.query.filter_by(id=1)
    row = (query.with_for_update() if lock else query).first()
    if row and not hmac.compare_digest(row.owner_digest, _owner_digest()):
        # A changed environment variable cannot take over an enrolled account.
        abort(404)
    return row


def _session_digest(token):
    return _digest("session", f'{_owner_digest()}:{session["owner_binding"]}:{token}')


def _active(owner):
    token = request.cookies.get(_cookie())
    if not (owner and owner.session_digest and token and session.get("owner_binding")
            and owner.session_started and owner.last_seen):
        return False
    now = utcnow()
    return (hmac.compare_digest(owner.session_digest, _session_digest(token))
            and now - ABSOLUTE < utc_timestamp(owner.session_started) <= now
            and now - IDLE < utc_timestamp(owner.last_seen) <= now)


@bp.before_app_request
def _remember_binding():
    if request.blueprint in {"auth", "demo", "invitations", "oidc"}:
        token = request.cookies.get(_cookie())
        if token and session.get("owner_binding"):
            g.previous_owner_session = _session_digest(token)


@bp.after_app_request
def _revoke_on_workspace_switch(response):
    # Normal sign-in, logout, demo start and workspace changes clear the signed
    # browser session. Invalidate the matching server credential as well.
    previous = g.get("previous_owner_session")
    if previous and not session.get("owner_binding"):
        with db.engine.begin() as conn:
            changed = conn.execute(update(AdminOwner).where(
                AdminOwner.id == 1, AdminOwner.session_digest == previous
            ).values(session_digest=None, last_seen=None, session_started=None,
                     version=AdminOwner.version + 1))
            if changed.rowcount:
                conn.execute(AdminEvent.__table__.insert().values(action="session_revoked"))
        response.delete_cookie(_cookie(), path="/", secure=current_app.config["SESSION_COOKIE_SECURE"],
                               httponly=True, samesite="Strict")
    return response


@bp.before_request
def _guard():
    if current_app.config["PRODUCTION"] and request.host_url.rstrip("/") != current_app.config["PUBLIC_URL"]:
        abort(404)
    try:
        address = email(_address())
    except ValueError:
        abort(404)
    if reserved_address(address) or not is_owner_email(address) or session.get("demo_token"):
        abort(404)
    if request.endpoint in _PUBLIC:
        return
    # All routes are private except explicit login and setup entry points.
    owner = _current_owner(lock=request.method == "POST")
    if not _active(owner):
        if request.method != "GET":
            abort(403)
        return redirect(url_for("admin.login"))
    g.platform_owner = owner
    now = utcnow()
    if request.method == "POST":
        owner.last_seen = now
    elif request.endpoint != "admin.live" and now - utc_timestamp(owner.last_seen) >= timedelta(seconds=30):
        # Never resurrect a revoked session while another browser is signing in.
        db.session.execute(update(AdminOwner).where(AdminOwner.id == 1,
            AdminOwner.session_digest == owner.session_digest).values(last_seen=now))
        db.session.commit()


@bp.after_request
def _activity(response):
    if request.method == "POST" and g.get("platform_owner") and response.status_code < 400:
        # Read-only form searches also count as activity.
        if db.session.is_modified(g.platform_owner):
            db.session.commit()
    return response


def admin_required(view):
    @wraps(view)
    def private(*args, **kwargs):
        if not g.get("platform_owner"):
            abort(403)
        return view(*args, **kwargs)
    return private


def _new_session(owner, action, codes=None):
    token = secrets.token_urlsafe(32)
    session.pop("owner_setup", None)
    session["owner_binding"] = secrets.token_urlsafe(32)
    _rotate_csrf()
    owner.session_digest = _session_digest(token)
    owner.session_started = owner.last_seen = utcnow()
    _event(action)
    db.session.commit()
    g.platform_owner = owner
    result = (make_response(render_template("admin/recovery.html", codes=codes))
              if codes else redirect(url_for("admin.dashboard"), 303))
    result.set_cookie(_cookie(), token, path="/", secure=current_app.config["SESSION_COOKIE_SECURE"],
                      httponly=True, samesite="Strict")
    return result


def _new_setup(owner_version=None):
    # Never place the mailbox code, seed or password in a cookie.
    raw = secrets.token_urlsafe(32)
    session["owner_setup"] = raw
    _rotate_csrf()
    return AdminSetup(id=_digest("setup", raw), owner_digest=_owner_digest(), attempts=5,
                      expires_at=utcnow() + SETUP_TTL, recovery_version=owner_version)


def _get_setup(enrolling):
    raw = session.get("owner_setup")
    if not raw:
        return None
    row = AdminSetup.query.filter_by(id=_digest("setup", raw), owner_digest=_owner_digest()).filter(
        AdminSetup.expires_at > utcnow(), AdminSetup.attempts > 0).with_for_update().first()
    if not row or bool(row.encrypted_totp) != enrolling:
        return None
    return row


def _consume_setup(row):
    result = db.session.execute(delete(AdminSetup).where(
        AdminSetup.id == row.id, AdminSetup.expires_at > utcnow(), AdminSetup.attempts > 0
    ).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        abort(409)


def _start_enrollment(owner_version=None):
    row = _new_setup(owner_version)
    row.encrypted_totp = _setup_cipher().encrypt(pyotp.random_base32().encode()).decode()
    db.session.add(row)
    db.session.commit()
    return redirect(url_for("admin.enroll"), 303)


def _failed_attempt(row):
    db.session.execute(update(AdminSetup).where(AdminSetup.id == row.id, AdminSetup.attempts > 0)
                       .values(attempts=AdminSetup.attempts - 1))
    db.session.commit()
    if row.attempts <= 0:
        session.pop("owner_setup", None)
        flash("Too many attempts. Start again.", "error")
        return redirect(url_for("admin.login"), 303)
    flash(_CODE_ERROR, "error")
    return redirect(request.path, 303)


@bp.post("/setup")
@limiter.limit("5 per hour")
def setup():
    if _current_owner():
        return redirect(url_for("admin.login"), 303)
    row = _new_setup()
    db.session.execute(delete(AdminSetup).where(AdminSetup.expires_at <= utcnow()))
    db.session.add(row)
    db.session.commit()
    if is_owner_email(request.form.get("email", "")):
        with limiter.shared_limit("5 per hour", scope="admin-mail", key_func=_owner_digest):
            code = f"{secrets.randbelow(100_000_000):08d}"
            row.code_digest = _digest("mail", row.id + code)
            _event("setup_requested")
            db.session.commit()
            if not verification.send_code(_address(), code, "en", admin=True):
                row.code_digest = None
                db.session.commit()
                current_app.logger.warning("Owner enrollment delivery unavailable")
    # Same response for an unknown address, never send to a submitted address.
    return redirect(url_for("admin.verify"), 303)


@bp.route("/verify", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def verify():
    if _current_owner() or not session.get("owner_setup"):
        return redirect(url_for("admin.login"))
    if request.method == "POST":
        row = _get_setup(False)
        if not row:
            return render_template("admin/verify.html", invalid=True), 422
        code = request.form.get("code", "").strip()
        if not (re.fullmatch("[0-9]{8}", code) and row.code_digest
                and hmac.compare_digest(row.code_digest, _digest("mail", row.id + code))):
            return _failed_attempt(row)
        _consume_setup(row)
        return _start_enrollment()
    return render_template("admin/verify.html")


def _step(secret, code, previous=-1):
    if not re.fullmatch("[0-9]{6}", code):
        return None
    totp = pyotp.TOTP(secret)
    current = totp.timecode(utcnow())
    for step in (current, current - 1, current + 1):
        if step > previous and hmac.compare_digest(totp.generate_otp(step), code):
            return step
    return None


def _password_error():
    password = request.form.get("password", "")
    if not 15 <= len(password) <= 256 or len(password.strip()) < 15 or len(set(password)) < 5:
        return "Use a unique password of 15 to 256 characters, ideally from your password manager."
    if password != request.form.get("confirm_password") or is_owner_email(password):
        return "Check that both passwords match and differ from your email."
    return None


def _make_codes(owner):
    codes = ["-".join(secrets.token_hex(3) for _ in range(4)) for _ in range(8)]
    owner.recovery_digests = [_recovery_digest(code.replace("-", "")) for code in codes]
    return codes


def _recovery_digest(code):
    return hashlib.sha256(("joju-recovery:" + code).encode()).hexdigest()


@bp.route("/enroll", methods=["GET", "POST"])
@limiter.limit("8 per minute", methods=["POST"])
def enroll():
    owner = _current_owner(lock=True)
    row = _get_setup(True)
    if not row or (owner.version if owner else None) != row.recovery_version:
        return redirect(url_for("admin.login"))
    secret = _secret(_setup_cipher(), row.encrypted_totp)
    if request.method == "POST":
        problem = _password_error()
        if problem:
            flash(problem, "error")
            return redirect(url_for("admin.enroll"), 303)
        step = _step(secret, request.form.get("code", "").strip())
        if step is None:
            return _failed_attempt(row)
        _consume_setup(row)
        if not owner:
            owner = AdminOwner(id=1, owner_digest=_owner_digest())
            db.session.add(owner)
        owner.password_hash = generate_password_hash(request.form["password"], method=_METHOD)
        owner.encrypted_totp = _cipher(owner, request.form["password"]).encrypt(secret.encode()).decode()
        owner.last_step = step
        codes = _make_codes(owner)
        try:
            db.session.flush()
            db.session.execute(delete(AdminSetup))
            return _new_session(owner, "enrolled", codes)
        except (IntegrityError, StaleDataError):
            db.session.rollback()
            abort(409)
    uri = pyotp.TOTP(secret).provisioning_uri(name="Owner", issuer_name="Joju")
    png = BytesIO()
    qrcode.make(uri, box_size=5, border=4).save(png, format="PNG")
    return render_template("admin/enroll.html", qr=base64.b64encode(png.getvalue()).decode(), secret=secret)


def _valid_password(owner, password):
    return bool(owner and 0 < len(password) <= 256 and check_password_hash(owner.password_hash, password))


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("8 per minute; 25 per hour", methods=["POST"])
def login():
    owner = _current_owner()
    if _active(owner):
        return redirect(url_for("admin.dashboard"))
    if not owner or request.method == "GET":
        return render_template("admin/login.html", enrolled=bool(owner))
    identity = is_owner_email(request.form.get("email", ""))
    password_ok = _valid_password(owner, request.form.get("password", ""))
    if identity and password_ok:
        code = request.form.get("code", "").strip()
        with limiter.shared_limit("10 per 5 minutes", scope="owner-mfa", key_func=_owner_digest):
            secret = _secret(_cipher(owner, request.form["password"]), owner.encrypted_totp)
            step = _step(secret, code, owner.last_step)
        if step is not None:
            owner.last_step = step
            return _new_session(owner, "login")
        recovery = code.lower().replace("-", "")
        if re.fullmatch("[a-f0-9]{24}", recovery):
            digest = _recovery_digest(recovery)
            if digest in owner.recovery_digests:
                owner.recovery_digests = [d for d in owner.recovery_digests if d != digest]
                owner.session_digest = None
                _event("recovery_used")
                db.session.flush()
                return _start_enrollment(owner.version)
    _event("login_failed")
    db.session.commit()
    flash(_LOGIN_ERROR, "error")
    return render_template("admin/login.html", enrolled=True), 401


@bp.post("/logout")
def logout():
    owner = g.platform_owner
    owner.session_digest = owner.last_seen = owner.session_started = None
    session.pop("owner_binding", None)
    _rotate_csrf()
    _event("logout")
    db.session.commit()
    result = redirect(url_for("admin.login"), 303)
    result.delete_cookie(_cookie(), path="/", secure=current_app.config["SESSION_COOKIE_SECURE"],
                         httponly=True, samesite="Strict")
    return result


@bp.route("/security", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def security():
    owner = g.platform_owner
    if request.method == "POST":
        step = None
        if _valid_password(owner, request.form.get("current_password", "")):
            secret = _secret(_cipher(owner, request.form["current_password"]), owner.encrypted_totp)
            step = _step(secret, request.form.get("code", "").strip(), owner.last_step)
        if step is None:
            _event("login_failed")
            db.session.commit()
            flash("Enter your current password and a fresh authenticator code.", "error")
            return redirect(url_for("admin.security"), 303)
        error = _password_error()
        if error:
            flash(error, "error")
            return redirect(url_for("admin.security"), 303)
        owner.last_step = step
        owner.password_hash = generate_password_hash(request.form["password"], method=_METHOD)
        owner.encrypted_totp = _cipher(owner, request.form["password"]).encrypt(secret.encode()).decode()
        return _new_session(owner, "password_changed", _make_codes(owner))
    return render_template("admin/security.html", remaining=len(owner.recovery_digests))


@bp.post("/users/<int:user_id>/suspension")
@limiter.limit("8 per minute")
def suspension(user_id):
    from .demo import DemoSession

    action = request.form.get("action")
    if request.form.get("confirm") != "1" or action not in ("enable", "disable"):
        abort(400)
    if not _valid_password(g.platform_owner, request.form.get("password", "")):
        _event("login_failed")
        db.session.commit()
        flash("The admin password was incorrect. No access changed.", "error")
        return redirect(url_for("admin.user_detail", user_id=user_id), 303)
    user = User.query.filter_by(id=user_id).with_for_update().first_or_404()
    if reserved_address(user.email) or DemoSession.query.filter_by(user_id=user_id).first():
        abort(404)
    if is_owner_email(user.email):
        abort(403)
    disable = action == "disable"
    if str(user.auth_version) != request.form.get("version") or bool(user.disabled_at) == disable:
        abort(409)
    counts = set_suspended(user, disable)
    _event("disabled" if disable else "enabled", user.id, **counts)
    db.session.commit()
    flash("Account disabled and credentials revoked." if disable else "Account enabled. A fresh sign-in is required.", "success")
    return redirect(url_for("admin.user_detail", user_id=user.id), 303)


admin_dashboard.register(bp, admin_required)
bp.add_url_rule("/privacy", "privacy", admin_required(trust.owner_inbox))
bp.add_url_rule("/privacy/close", "close_contact", admin_required(trust.close_contact), methods=["POST"])
bp.add_url_rule("/privacy/publish", "publish_operator", admin_required(trust.publish_operator), methods=["POST"])
