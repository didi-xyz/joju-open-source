"""Flask application factory."""

import os
import secrets
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, request
from flask_login import current_user
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .extensions import csrf, db, limiter, login_manager, migrate
from .production import check_production, configure_production, release


def _flag(name, default=False):
    return os.getenv(name, str(default)).lower() in {"true", "1", "yes", "on"}


def _local_database(instance_path):
    """Keep existing installations on their original file without copying data."""
    instance = Path(instance_path)
    if not (instance / "joju.db").exists() and (instance / "folio.db").is_file():
        return "sqlite:///folio.db"
    return "sqlite:///joju.db"


def create_app(config=None):
    load_dotenv()
    app = Flask(__name__, instance_relative_config=True)
    environment = os.getenv("APP_ENV", "development").strip().lower()
    if environment not in {"development", "test", "testing", "production"}:
        raise RuntimeError("Set APP_ENV to development, testing or production.")
    production = environment == "production"
    database_url = os.getenv("DATABASE_URL") or _local_database(app.instance_path)
    for alias in ("postgres://", "postgresql://"):
        if database_url.startswith(alias):
            database_url = database_url.replace(alias, "postgresql+psycopg://", 1)
    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY") or (None if production else secrets.token_hex(32)),
        LEGAL_REVIEWED_VERSION=os.getenv("LEGAL_REVIEWED_VERSION"),
        OPERATOR_COUNTRY=os.getenv("OPERATOR_COUNTRY", "CH"),
        OPERATOR_WEBSITE=os.getenv("OPERATOR_WEBSITE", ""),
        OPERATOR_NAME=os.getenv("OPERATOR_NAME", ""),
        OPERATOR_ADDRESS=os.getenv("OPERATOR_ADDRESS", ""),
        OPERATOR_CONTACT=os.getenv("OPERATOR_CONTACT", ""),
        OPERATOR_PROCESSING=os.getenv("OPERATOR_PROCESSING", ""),
        DEMO_MODE=_flag("DEMO_MODE") and not production,
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        # Salary and employee identifiers must not appear in SQL error logs.
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "hide_parameters": True},
        MAX_CONTENT_LENGTH=6 * 1024 * 1024,
        OPENAI_API_KEY=os.getenv("OPENAI_API_KEY"),
        MCP_REDIRECT_URI=os.getenv("MCP_REDIRECT_URI"),
        RECEIPT_MODEL=os.getenv("RECEIPT_MODEL") or "gpt-4.1-mini",
        SESSION_COOKIE_SECURE=production,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # A late asset response must never overwrite rotated CSRF or workspace state.
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        WTF_CSRF_TIME_LIMIT=12 * 60 * 60,
        RATELIMIT_STORAGE_URI=os.getenv("RATELIMIT_STORAGE_URI", "memory://"),
        RATELIMIT_DEFAULT="600 per minute",
        SMTP_HOST=os.getenv("SMTP_HOST"), SMTP_PORT=int(os.getenv("SMTP_PORT", "587")),
        SMTP_USERNAME=os.getenv("SMTP_USERNAME"), SMTP_PASSWORD=os.getenv("SMTP_PASSWORD"),
        SMTP_FROM=os.getenv("SMTP_FROM"), SMTP_STARTTLS=_flag("SMTP_STARTTLS", True),
        SMTP_SSL=_flag("SMTP_SSL"), PUBLIC_URL=os.getenv("PUBLIC_URL", "").rstrip("/"),
        MAILBOX_KEY=os.getenv("MAILBOX_KEY"),
        TRUST_PROXY=_flag("TRUST_PROXY"),
        TRUSTED_COUNTRY_HEADER=os.getenv("TRUSTED_COUNTRY_HEADER", "").strip(),
        GOOGLE_CLIENT_ID=os.getenv("GOOGLE_CLIENT_ID", ""),
        ADMIN_EMAIL=os.getenv("ADMIN_EMAIL", ""),
        GOOGLE_CLIENT_SECRET=os.getenv("GOOGLE_CLIENT_SECRET", ""),
        MICROSOFT_CLIENT_ID=os.getenv("MICROSOFT_CLIENT_ID", ""),
        MICROSOFT_CLIENT_SECRET=os.getenv("MICROSOFT_CLIENT_SECRET", ""),
    )
    if config:
        app.config.update(config)
    app.config["PRODUCTION"] = production
    if production:
        configure_production(app)
    from .public_urls import public_origin
    with app.app_context():
        origin = public_origin()
    host = origin.split("://")[-1]
    app.jinja_env.globals.update(public_origin=origin, public_host=host,
                                 site_label=host if app.config.get("PUBLIC_URL") else "Joju")
    if app.config["TRUST_PROXY"]:
        # Only enable behind one trusted proxy that replaces the forwarding headers.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    Path(app.instance_path).mkdir(exist_ok=True)
    db.init_app(app)
    migrate.init_app(app, db)
    # Expose the lazy proxy without loading a user on the public generator.
    login_manager.init_app(app, add_context_processor=False)
    app.jinja_env.globals["current_user"] = current_user

    @app.before_request
    def receipt_limit():
        # Allow full-resolution camera photos, before CSRF reads the multipart body.
        if request.endpoint == "mcp.rpc" or request.blueprint == "assistant":
            request.max_content_length = 65536
        elif request.blueprint == "chat":
            request.max_content_length = 4096
        elif request.blueprint == "mailbox":
            request.max_content_length = 65536
        elif request.blueprint == "presence":
            request.max_content_length = 256
        elif request.endpoint == "discovery.contact":
            request.max_content_length = 2048
        elif request.blueprint in ("admin", "mcp_oauth", "account", "webhooks", "partner"):
            request.max_content_length = 16 * 1024
        elif request.endpoint in {"receipts.upload", "receipt_intake.upload"} or request.path == "/api/expenses/receipt-upload":
            request.max_content_length = 13 * 1024 * 1024
        elif request.endpoint == "api.attachments" and request.method == "POST":
            request.max_content_length = 16 * 1024 * 1024

    csrf.init_app(app)
    limiter.init_app(app)

    from . import access, api, auth, guest, integrations, invitations, mailbox, pages, projects, receipts, rendering, reports, seed
    from . import admin, assistant, automations, demo, discovery, expenses, mcp, mcp_oauth, oidc, payroll, presence, receipt_intake
    from . import bank  # noqa: F401 - attach CAMT handlers to the authenticated API

    from . import account, webhooks
    app.register_blueprint(webhooks.bp)

    from . import agreements
    app.jinja_env.globals.update(legal_edition=agreements.edition, legal_approved=agreements.approved)
    app.register_blueprint(auth.bp)
    app.register_blueprint(account.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(oidc.bp)
    app.jinja_env.globals["enabled_providers"] = oidc.enabled_providers
    app.register_blueprint(demo.bp)
    app.register_blueprint(api.bp)
    app.register_blueprint(api.lifecycle.public)
    app.register_blueprint(pages.bp)
    app.register_blueprint(discovery.bp)
    app.register_blueprint(guest.bp)
    app.register_blueprint(reports.bp)
    app.register_blueprint(rendering.bp)
    app.register_blueprint(invitations.bp)
    app.register_blueprint(integrations.bp)
    app.register_blueprint(receipts.bp)
    app.register_blueprint(receipt_intake.bp)
    app.register_blueprint(automations.bp)
    app.register_blueprint(assistant.bp)
    app.register_blueprint(mcp.bp)
    app.register_blueprint(mcp_oauth.bp)
    app.register_blueprint(projects.bp)
    app.register_blueprint(expenses.bp)
    app.register_blueprint(payroll.bp)
    app.register_blueprint(mailbox.bp)
    from . import api_sandbox, chat, workspace_api, workspace_delivery
    from . import credit_notes, partner_oauth
    app.register_blueprint(partner_oauth.bp)
    app.register_blueprint(credit_notes.bp)
    app.register_blueprint(workspace_delivery.bp)
    api_sandbox.register(app)
    app.register_blueprint(chat.bp)
    workspace_api.register(app)
    presence.configure(app)
    app.before_request(agreements.require_current)
    app.before_request(access.authorize_workspace)
    app.cli.add_command(seed.seed_demo)
    app.cli.add_command(check_production)
    app.cli.add_command(release)

    @app.get("/healthz")
    @limiter.exempt
    def health():
        db.session.execute(db.text("SELECT 1"))
        return jsonify(status="ok")

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return jsonify(error="Please sign in again."), 401
        return redirect("/login")

    @app.errorhandler(StaleDataError)
    @app.errorhandler(IntegrityError)
    def conflict(error):
        db.session.rollback()
        return jsonify(error="The record changed or already exists. Reload before saving."), 409

    @app.errorhandler(HTTPException)
    def http_error(error):
        if request.path.startswith("/api/"):
            return jsonify(error=error.description), error.code
        return error

    @app.errorhandler(ValueError)
    def validation_error(error):
        db.session.rollback()
        return jsonify(error=str(error)), 422

    from .api_protocol import finish
    app.after_request(finish)

    @app.after_request
    def headers(response):
        public = request.endpoint in discovery.PUBLIC_PAGES or request.endpoint in {
            "static", "discovery.robots", "discovery.sitemap", "discovery.openapi", "discovery.resources",
            "discovery.api_quickstart", "discovery.connector_guide", "workspace_contract",
        }
        if not public or request.method not in {"GET", "HEAD"}:
            response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        # HTTPS CSRF checks require the submitting page's same-origin Referer.
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-eval'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "font-src 'self' data:; frame-src 'self' blob:; object-src 'none'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'self'"
        )
        if request.blueprint == "partner":
            from flask import g
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace(
                "frame-ancestors 'self'", "frame-ancestors 'none'")
            if request.endpoint in {"partner.authorize","partner.consent"}:
                callback = g.get("oauth_callback", "")
                response.headers["Content-Security-Policy"] = (
                    "default-src 'none'; img-src 'self'; style-src 'self'; font-src 'self'; "
                    "base-uri 'none'; frame-ancestors 'none'; form-action 'self' " + callback)
        if request.blueprint in ("admin", "mcp_oauth"):
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
                "script-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
            )
        if request.endpoint in ("mcp_oauth.authorize", "mcp_oauth.consent") and mcp_oauth.allowed_callback():
            response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace(
                "form-action 'self'", "form-action 'self' " + mcp_oauth.allowed_callback())
        if production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    return app
