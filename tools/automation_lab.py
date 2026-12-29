"""Temporary local Joju for testing workflows with fictional data. Python 3.11+."""

import os
from pathlib import Path
import secrets
import sys

from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def create_lab():
    # Ignore configured SQL, SMTP, Redis, OAuth and recognition services, even with a local .env.
    os.environ["APP_ENV"] = "testing"
    from app import create_app
    from app.extensions import db
    from app.integrations import ApiKey, ASSISTANT_PERMISSIONS, _rotate
    from app.services import new_business

    app = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "DEMO_MODE": False,
            "SMTP_HOST": None,
            "TESTING": True,
            "RATELIMIT_ENABLED": False,
            "SESSION_COOKIE_SECURE": False,
            "SECRET_KEY": secrets.token_hex(32),
            "OPENAI_API_KEY": None,
            "MCP_REDIRECT_URI": None,
            "PUBLIC_URL": "",
            "TRUST_PROXY": False,
            "GOOGLE_CLIENT_ID": None,
            "MICROSOFT_CLIENT_ID": None,
            "TRUSTED_HOSTS": ["127.0.0.1"],
        }
    )
    password = secrets.token_urlsafe(18)
    with app.app_context():
        db.create_all()
        owner, oid = new_business("Sandbox owner", "Joju Sandbox", "owner@sandbox.test", password)
        key = ApiKey(
            organization_id=oid,
            created_by=owner.id,
            name="Local test assistant",
            scope="assistant",
            permissions=list(ASSISTANT_PERMISSIONS),
        )
        token = _rotate(key)
        db.session.add(key)
        db.session.commit()
    return app, password, token


if __name__ == "__main__":
    app, password, token = create_lab()
    # Single-threaded access to a single in-memory SQLite connection.
    with make_server("127.0.0.1", 0, app) as server:
        print("Local test database only. Stop with Ctrl+C to discard it. Use fictional data.")
        print(f"JOJU_LAB_URL=http://127.0.0.1:{server.server_port}")
        print("JOJU_API_KEY=" + token)
        print("Sign in locally as owner@sandbox.test with temporary password", password, flush=True)
        server.serve_forever()
