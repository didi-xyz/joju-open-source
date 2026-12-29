"""One-use mailbox proofs. Only an opaque random handle goes into the signed cookie."""

import hashlib
import hmac
import re
import secrets
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.message import EmailMessage
from threading import BoundedSemaphore

from flask import current_app, flash, redirect, session, url_for
from flask_limiter.errors import RateLimitExceeded
from sqlalchemy import delete, update

from .extensions import db, limiter
from .i18n import request_language, translate
from .models import EmailChallenge, User, utc_timestamp, utcnow
from .public_urls import public_origin
from .suspension import current_flow, locked_account

LIFETIME = timedelta(minutes=10)
COOLDOWN = timedelta(seconds=60)
ATTEMPTS = 5


def send_code(address, code, language, *, admin=False):
    subject = translate(language, "Your Joju verification code",
        "Dein Joju-Bestätigungscode", "Votre code de vérification Joju", "Il tuo codice di verifica Joju")
    intro = translate(language, "Enter this code in the Joju tab where you requested it.",
        "Gib diesen Code im Joju-Tab ein, in dem du ihn angefordert hast.",
        "Saisissez ce code dans l’onglet Joju où vous l’avez demandé.",
        "Inserisci questo codice nella scheda Joju in cui lo hai richiesto.")
    notice = translate(language,
        "The code expires in 10 minutes. Never share it. If you didn’t request it, ignore this email.",
        "Der Code ist 10 Minuten gültig. Gib ihn nicht weiter. Wenn du ihn nicht angefordert hast, ignoriere diese E-Mail.",
        "Le code est valable 10 minutes. Ne le partagez jamais. Si vous ne l’avez pas demandé, ignorez cet e-mail.",
        "Il codice è valido per 10 minuti. Non condividerlo. Se non lo hai richiesto, ignora questa email.")
    if admin:
        subject = "Joju owner access setup"
        intro = (f"Use this code only to set up the Joju owner panel at {public_origin()}/admin. "
                 "It grants access to all customer account controls. Never give it to another person.")
    return _send_message(address, subject, f"{intro}\n\n{code}\n\n{notice}")


def _send_message(address, subject, body):
    settings = current_app.config
    if not settings["SMTP_HOST"] or not settings["SMTP_FROM"]:
        return False
    if settings["SMTP_USERNAME"] and not (settings["SMTP_SSL"] or settings["SMTP_STARTTLS"]):
        return False
    message = EmailMessage()
    message["From"] = settings["SMTP_FROM"]
    message["To"] = address
    message["Subject"] = subject
    message.set_content(f"{body}\n\nJoju · {public_origin()}")
    try:
        context = ssl.create_default_context()
        host, port = settings["SMTP_HOST"], settings["SMTP_PORT"]
        with (smtplib.SMTP_SSL(host, port, timeout=12, context=context) if settings["SMTP_SSL"]
              else smtplib.SMTP(host, port, timeout=12)) as smtp:
            if not settings["SMTP_SSL"] and settings["SMTP_STARTTLS"]:
                smtp.starttls(context=context)
            if settings["SMTP_USERNAME"]:
                smtp.login(settings["SMTP_USERNAME"], settings["SMTP_PASSWORD"])
            smtp.send_message(message)
    except (OSError, ValueError, UnicodeError):
        current_app.logger.warning("Verification email delivery failed")
        return False
    return True


def _handle():
    value = session.get("mail_proof")
    return hashlib.sha256(value.encode()).hexdigest() if value else None


def _digest(handle, code):
    secret = current_app.secret_key
    key = secret.encode() if isinstance(secret, str) else secret
    return hmac.new(key, f"joju-verify:{handle}:{code}".encode(), hashlib.sha256).hexdigest()


def pending():
    key = _handle()
    if key:
        return EmailChallenge.query.filter_by(id=key).filter(
            EmailChallenge.expires_at > utcnow(), EmailChallenge.attempts > 0,
            EmailChallenge.payload["action"].as_string() != "reset").first()


def _new_code():
    return f"{secrets.randbelow(100_000_000):08d}"


def _issue(address, payload, previous=None):
    now = utcnow()
    key = hashlib.sha256(address.encode()).hexdigest()
    with limiter.shared_limit("5 per hour", scope="verify-email", key_func=lambda: key):
        db.session.execute(delete(EmailChallenge).where(EmailChallenge.expires_at <= now)
                           .execution_options(synchronize_session=False))
        if previous:
            # Rotate the browser handle, invalidating every copy of the earlier code.
            removed = db.session.execute(delete(EmailChallenge).where(
                EmailChallenge.id == previous, EmailChallenge.sent_at <= now - COOLDOWN,
                EmailChallenge.attempts > 0, EmailChallenge.expires_at > now)
                .execution_options(synchronize_session=False))
            if not removed.rowcount:
                db.session.rollback()
                return False
        token = secrets.token_urlsafe(32)
        handle = hashlib.sha256(token.encode()).hexdigest()
        code = _new_code()
        db.session.add(EmailChallenge(id=handle, email=address, payload=payload,
            code_digest=_digest(handle, code), attempts=ATTEMPTS, sent_at=now, expires_at=now + LIFETIME))
        db.session.commit()
    session["mail_proof"] = token
    if not send_code(address, code, request_language()):
        # Never accept a code if delivery failed. Keep the request for a retry.
        db.session.execute(update(EmailChallenge).where(EmailChallenge.id == handle).values(code_digest=""))
        db.session.commit()
        flash(translate(request_language(),
            "We couldn’t send the code. Check your address or try again in one minute.",
            "Der Code konnte nicht gesendet werden. Prüfe die Adresse oder versuche es in einer Minute erneut.",
            "Envoi impossible. Vérifiez votre adresse ou réessayez dans une minute.",
            "Invio non riuscito. Controlla l’indirizzo o riprova tra un minuto."), "error")
    return True


def begin(address, payload):
    _issue(address, payload)
    return redirect(url_for("auth.verify_email", lang=request_language()))


def resend():
    row = pending()
    if not row or utc_timestamp(row.sent_at) > utcnow() - COOLDOWN:
        return False
    return _issue(row.email, row.payload, row.id)


def consume(code, *, reset=False):
    """A single conditional write wins across simultaneous attempts and processes."""
    key = _reset_handle() if reset else _handle()
    if not key:
        return None
    code = code.strip()
    action = EmailChallenge.payload["action"].as_string()
    valid = (EmailChallenge.id == key, EmailChallenge.attempts > 0, EmailChallenge.expires_at > utcnow(),
             action == "reset" if reset else action != "reset")
    if re.fullmatch("[0-9]{8}", code):
        claimed = db.session.execute(delete(EmailChallenge).where(
            *valid, EmailChallenge.code_digest == _digest(key, code)
        ).returning(EmailChallenge.email, EmailChallenge.payload)).first()
        if claimed:
            if reset:
                clear_reset()
            else:
                session.pop("mail_proof", None)
            # Burn the proof even when signup loses a race or an invitation was revoked.
            db.session.commit()
            return claimed.email, claimed.payload
    db.session.execute(update(EmailChallenge).where(*valid).values(attempts=EmailChallenge.attempts - 1))
    if reset:
        db.session.execute(delete(EmailChallenge).where(
            EmailChallenge.id == key, (EmailChallenge.attempts <= 0) | (EmailChallenge.expires_at <= utcnow())
        ))
        # Count invalid attempts in the cookie too, so the response does not
        # reveal whether a challenge was issued. The database is authoritative.
        session["reset_tries"] = session.get("reset_tries", 0) + 1
        if session["reset_tries"] >= ATTEMPTS:
            clear_reset()
    db.session.commit()
    return None


# Keep SMTP latency and even the account lookup out of the HTTP response.
# Bound both delivery concurrency and queued work per Gunicorn process.
_reset_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="joju-reset")
_reset_capacity = BoundedSemaphore(10)


def clear_reset():
    for name in ("reset_proof", "reset_until", "reset_tries"):
        session.pop(name, None)


def _reset_handle():
    token = session.get("reset_proof")
    if not token:
        return None
    handle = hashlib.sha256(f"reset:{token}".encode()).hexdigest()
    if session.get("reset_until", 0) > utcnow().timestamp():
        return handle
    db.session.execute(delete(EmailChallenge).where(EmailChallenge.id == handle))
    db.session.commit()
    clear_reset()
    return None


def start_reset(address, language):
    # Apply identical limits whether or not this email belongs to a user.
    key = hashlib.sha256(address.encode()).hexdigest()
    try:
        with limiter.shared_limit("1 per minute;5 per hour", scope="password-recovery", key_func=lambda: key):
            old_handle = _reset_handle()
            now = utcnow()
            session.update(reset_proof=secrets.token_urlsafe(32), reset_tries=0,
                           reset_until=(now + LIFETIME).timestamp())
            handle = _reset_handle()
            db.session.execute(delete(EmailChallenge).where(
                (EmailChallenge.expires_at <= now) | (EmailChallenge.id == old_handle)))
            db.session.commit()
            if not _reset_capacity.acquire(blocking=False):
                current_app.logger.warning("Password recovery queue is full")
                return
            try:
                job = _reset_workers.submit(_deliver_reset, current_app._get_current_object(),
                                            address, language, now, handle)
            except RuntimeError:
                _reset_capacity.release()
                current_app.logger.warning("Password recovery queue unavailable")
            else:
                job.add_done_callback(lambda _: _reset_capacity.release())
    except RateLimitExceeded:
        # Preserve the existing code on a double submit. Use the same redirect.
        return


def _deliver_reset(app, address, language, issued, handle):
    from .auth import reserved_address

    with app.app_context():
        try:
            user = User.query.filter_by(email=address).first()
            if (reserved_address(address) or not current_flow(user, issued.timestamp())
                    or not user.email_verified_at or not user.password_hash):
                return
            payload = {"action": "reset", "user_id": user.id, "auth_version": user.auth_version}
            db.session.rollback()  # Do not hold a database connection while SMTP runs.
            code = _new_code()
            subject = translate(language, "Reset your Joju password", "Joju-Passwort zurücksetzen",
                                "Réinitialiser votre mot de passe Joju", "Reimposta la password di Joju")
            note = translate(language,
                "Enter this code in the tab where you requested a password reset. It expires in 10 minutes. "
                "Never share it. If you didn’t request a reset, ignore this email.",
                "Gib den Code in dem Tab ein, in dem du das Zurücksetzen angefordert hast. Er gilt 10 Minuten. "
                "Gib ihn niemals weiter. Falls du das nicht angefordert hast, ignoriere diese E-Mail.",
                "Saisissez le code dans l’onglet où vous avez demandé la réinitialisation. Il est valable 10 minutes. "
                "Ne le communiquez à personne. Si vous n’avez rien demandé, ignorez ce message.",
                "Inserisci il codice nella scheda in cui hai richiesto il ripristino. È valido per 10 minuti. "
                "Non condividerlo. Se non hai richiesto il ripristino, ignora questa email.")
            if not _send_message(address, subject, f"{note}\n\n{code}"):
                return
            # Publish only delivered codes and recheck account changes during delivery.
            user = locked_account(id=payload["user_id"], email=address)
            if (not current_flow(user, issued.timestamp()) or user.auth_version != payload["auth_version"]
                    or issued + LIFETIME <= utcnow()):
                return
            db.session.add(EmailChallenge(id=handle, email=address, payload=payload,
                code_digest=_digest(handle, code), attempts=ATTEMPTS, sent_at=issued, expires_at=issued + LIFETIME))
            db.session.commit()
        except Exception:
            # Never include recipient addresses, codes or SQL parameters in logs.
            app.logger.warning("Password recovery delivery failed")


def notify_password_changed(address, language):
    subject = translate(language, "Your Joju password was changed", "Dein Joju-Passwort wurde geändert",
                        "Votre mot de passe Joju a été modifié", "La tua password di Joju è stata modificata")
    note = translate(language,
        "Your password was reset and all sessions were signed out. If this wasn’t you, secure your email account "
        "and reset your Joju password immediately.",
        "Dein Passwort wurde zurückgesetzt. Alle Sitzungen wurden beendet. Falls du das nicht warst, sichere "
        "dein E-Mail-Konto und setze dein Joju-Passwort sofort zurück.",
        "Votre mot de passe a été réinitialisé et toutes les sessions fermées. Si ce n’était pas vous, sécurisez "
        "votre messagerie et réinitialisez immédiatement votre mot de passe Joju.",
        "La password è stata reimpostata e tutte le sessioni sono state chiuse. Se non sei stato tu, proteggi "
        "il tuo account email e reimposta subito la password di Joju.")
    _send_message(address, subject, note)
