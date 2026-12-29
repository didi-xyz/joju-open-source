"""Deployment guardrails and a read-only, secret-free release check."""

import re
from urllib.parse import urlsplit

import click
from flask import abort, current_app, request
from flask.cli import with_appcontext
from sqlalchemy.exc import SQLAlchemyError

from .extensions import db, limiter


def database_size():
    """Logical database allocation only. Host logs and other disk usage are separate."""
    if db.engine.dialect.name == "postgresql":
        return db.session.scalar(db.text("SELECT pg_size_pretty(pg_database_size(current_database()))"))
    return None


def configure_production(app):
    config = app.config
    if app.debug or not config["SESSION_COOKIE_SECURE"] or not config.get("WTF_CSRF_ENABLED", True):
        raise RuntimeError("Production requires debug off, secure cookies and CSRF protection.")
    if not app.secret_key or len(app.secret_key.strip()) < 32:
        raise RuntimeError("Set a random SECRET_KEY of at least 32 characters for production.")
    if config.get("MAILBOX_KEY") and len(config["MAILBOX_KEY"].strip()) < 32:
        raise RuntimeError("Use at least 32 random characters for MAILBOX_KEY.")
    # PUBLIC_URL is an origin, used for customer links and invitations.
    origin = config["PUBLIC_URL"]
    try:
        url = urlsplit(origin)
        port = url.port
    except ValueError:
        raise RuntimeError("Invalid PUBLIC_URL.") from None
    if (not re.fullmatch(r"https://[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]+)?", origin)
            or not url.hostname or port == 0 or ".." in url.hostname):
        raise RuntimeError("Set PUBLIC_URL to the HTTPS origin of the site, e.g. https://billing.example.org.")
    if config["SMTP_HOST"] and not (config["SMTP_SSL"] or config["SMTP_STARTTLS"]):
        raise RuntimeError("Use STARTTLS or implicit TLS for production email.")
    hosts = [url.hostname]
    # Before DNS verification Render checks readiness on the service's exact
    # hostname. Never trust every tenant on the shared onrender.com suffix.
    service_host = config.get("RENDER_EXTERNAL_HOSTNAME")
    if service_host:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*[.]onrender[.]com", service_host):
            raise RuntimeError("Invalid Render service hostname.")
        hosts.append(service_host)
        if url.hostname == "joju.ch":
            hosts.append("www.joju.ch")
    config.update(DEMO_MODE=False, TRUSTED_HOSTS=hosts, PREFERRED_URL_SCHEME="https")

    # Flask's default includes the raw path and exception text. Either can
    # contain a private document URL, SQL parameters or mail credentials.
    def log_request_error(exc_info):
        app.logger.error("Request failed endpoint=%s method=%s exception=%s",
                         request.endpoint, request.method, exc_info[0].__name__)

    app.log_exception = log_request_error

    @app.before_request
    def require_https():
        # The private container health probe uses plain HTTP with the canonical Host.
        # Never redirect credentials or POST bodies based on incoming headers.
        if request.path != "/healthz" and not request.is_secure:
            abort(400, "HTTPS is required.")


@click.command("release")
@with_appcontext
def release():
    """Run both pre-deploy steps without depending on a shell in Docker."""
    from flask_migrate import upgrade

    if not current_app.config["PRODUCTION"]:
        raise click.ClickException("Run release only with APP_ENV=production.")
    upgrade()
    click.get_current_context().invoke(check_production)


@click.command("check-production")
@with_appcontext
def check_production():
    """Check release settings and dependencies without printing credentials."""
    from .admin import _address, _owner_digest, is_owner_email
    from .agreements import approved, edition
    from .trust import operator_details
    from .auth import DEMO_CREDENTIALS, reserved_address
    from .models import AdminOwner, User
    from .validation import email

    config = current_app.config
    failures = []
    if not config["PRODUCTION"]:
        failures.append("Set APP_ENV=production and configure the HTTPS origin, secret and proxy.")
    if not approved():
        failures.append(f"Review the legal documents and set LEGAL_REVIEWED_VERSION to {edition()} after approval.")
    if config["DEMO_MODE"]:
        failures.append("Disable DEMO_MODE.")
    if db.engine.dialect.name != "postgresql":
        failures.append("Configure the production PostgreSQL database.")
    try:
        operator = operator_details()
        if not operator:
            failures.append("Check OPERATOR_NAME, country, public website and optional monitored email. Independent installations also require a postal address.")
        elif not _address() and not operator["contact"]:
            failures.append("Set ADMIN_EMAIL for the reply inbox or OPERATOR_CONTACT for monitored public email.")
        usage = database_size()
        if usage:
            click.echo(f"PostgreSQL database size {usage}.")
        if User.query.filter(User.email.in_(DEMO_CREDENTIALS)).with_entities(User.id).first():
            failures.append("Demo accounts found. Use a clean production database.")
        if _address():
            try:
                valid = is_owner_email(email(_address())) and not reserved_address(_address())
            except ValueError:
                valid = False
            binding = db.session.query(AdminOwner.owner_digest).scalar()
            if not valid or (binding and binding != _owner_digest()):
                failures.append("Check ADMIN_EMAIL against the configured platform owner.")
            elif not binding and (not config["SMTP_HOST"] or not config["SMTP_FROM"]):
                failures.append("Configure SMTP for owner enrollment.")
            else:
                click.echo("Owner access configured. Multifactor authentication is required.")
    except SQLAlchemyError:
        failures.append("Check the database connection and run the migrations.")
    if (not config.get("RATELIMIT_ENABLED", True)
            or not config["RATELIMIT_STORAGE_URI"].startswith(("redis://", "rediss://"))):
        failures.append("Configure shared Redis rate limits.")
    else:
        try:
            reachable = limiter.storage.check()
        except Exception:
            reachable = False
        if not reachable:
            failures.append("Cannot reach the rate limit store.")
    if not config["SMTP_HOST"] or not config["SMTP_FROM"]:
        click.echo("Email is not configured. Account verification and invitation emails are unavailable.")
    elif config["SMTP_USERNAME"] and not config["SMTP_PASSWORD"]:
        failures.append("Configure the SMTP credential in the provider's secret settings.")
    if failures:
        raise click.ClickException("\n".join(failures))
    click.echo("Production configuration, database and rate limit checks passed.")
