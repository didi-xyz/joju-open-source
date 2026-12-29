"""Production-only checks use isolated databases and the Flask test transport."""

import re
import secrets

import pytest

from app import create_app
from app.auth import DEMO_EMAIL, DEMO_PASSWORD
from app.extensions import db
from app.services import new_business

ORIGIN = "https://joju.example"


@pytest.fixture
def build(monkeypatch):
    monkeypatch.setattr("app.load_dotenv", lambda: None)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("TRUST_PROXY", "false")
    monkeypatch.setenv("SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("PUBLIC_URL", ORIGIN)
    monkeypatch.setenv("RATELIMIT_STORAGE_URI", "memory://")
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("FLASK_DEBUG", raising=False)

    def factory(**overrides):
        return create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", **overrides})
    return factory


def test_owner_preflight_is_optional_and_redacted(build):
    app = build(ADMIN_EMAIL="owner@example.test", SMTP_HOST="mail.example",
                SMTP_FROM="sender@example.test", SMTP_STARTTLS=True)
    with app.app_context():
        db.create_all()
    cli = app.test_cli_runner()
    result = cli.invoke(args=["check-production"])
    assert "Owner access configured" in result.output and "owner@example.test" not in result.output
    app.config["ADMIN_EMAIL"] = "invalid"
    assert "Check ADMIN_EMAIL" in cli.invoke(args=["check-production"]).output
    app.config["ADMIN_EMAIL"] = ""
    assert "Owner access configured" not in cli.invoke(args=["check-production"]).output
    assert app.test_client().get("/admin/login", base_url=ORIGIN).status_code == 404


@pytest.mark.parametrize("url", [
    "http://joju.example", "https://", "https://a:b@joju.example",
    "https://.joju.example", "https://joju.example/path", "https://joju.example#x",
    "https://joju.example?test=1", "https://joju.example:99999",
])
def test_reject_invalid_public_origin(build, url):
    with pytest.raises(RuntimeError, match="PUBLIC_URL"):
        build(PUBLIC_URL=url)


def test_bad_settings_fail_closed(build, monkeypatch):
    for overrides in ({"SECRET_KEY": "x"}, {"DEBUG": True}, {"SESSION_COOKIE_SECURE": False},
                      {"WTF_CSRF_ENABLED": False},
                      {"SMTP_HOST": "mail.example", "SMTP_STARTTLS": False, "SMTP_SSL": False}):
        with pytest.raises(RuntimeError):
            build(**overrides)
    monkeypatch.setenv("APP_ENV", "prodution")
    with pytest.raises(RuntimeError, match="APP_ENV"):
        build()


def test_host_https_and_proxy_checks(build, monkeypatch):
    app = build()
    client = app.test_client()
    assert not app.config["DEMO_MODE"]
    assert client.get("/healthz", base_url="http://joju.example").status_code == 200
    for base in ("http://joju.example", "https://wrong.example", "https://joju.example.other"):
        assert client.get("/login", base_url=base, headers={"X-Forwarded-Proto": "https"}).status_code == 400
    response = client.get("/login", base_url=ORIGIN)
    assert response.status_code == 200
    assert "Secure" in response.headers["Set-Cookie"]
    assert "HttpOnly" in response.headers["Set-Cookie"]
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000"
    assert client.post("/login", base_url=ORIGIN).status_code == 400
    monkeypatch.setenv("TRUST_PROXY", "true")
    client = build().test_client()
    assert client.get("/login", base_url="http://joju.example",
                      headers={"X-Forwarded-Proto": "https"}).status_code == 200


def test_render_readiness_before_dns_and_after_verification(build):
    app = build(RENDER_EXTERNAL_HOSTNAME="joju-abc.onrender.com", PUBLIC_URL="https://joju.ch")
    client = app.test_client()
    for host in ("joju-abc.onrender.com", "joju.ch", "www.joju.ch"):
        assert client.get("/healthz", base_url=f"http://{host}").status_code == 200
    assert client.get("/healthz", base_url="https://other.onrender.com").status_code == 400
    assert client.get("/login", base_url="http://joju-abc.onrender.com").status_code == 400
    with pytest.raises(RuntimeError, match="hostname"):
        build(RENDER_EXTERNAL_HOSTNAME=".onrender.com")


def test_release_runs_migrations_before_validation_and_propagates_failure(build, tmp_path):
    app = build(SQLALCHEMY_DATABASE_URI=f"sqlite:///{tmp_path / 'release.sqlite'}",
                SMTP_HOST="smtp.example", SMTP_USERNAME="resend",
                SMTP_FROM="Joju <test@example.org>", SMTP_PASSWORD="")
    for _ in range(2):
        result = app.test_cli_runner().invoke(args=["release"])
        assert result.exit_code == 1, result.exception
        assert "Configure the SMTP credential" in result.output
        assert "Configure the production PostgreSQL database" in result.output
        assert "Check the database connection" not in result.output
        with app.app_context():
            assert db.session.execute(db.text("SELECT COUNT(*) FROM alembic_version")).scalar() == 1
            db.engine.dispose()


def test_demo_credentials_and_sessions_blocked_and_preflight_is_private(build):
    app = build()
    with app.app_context():
        db.create_all()
        user, oid = new_business("Demo", "Demo", DEMO_EMAIL, DEMO_PASSWORD)
        db.session.commit()
        uid = str(user.id)
    client = app.test_client()
    html = client.get("/login", base_url=ORIGIN).text
    token = re.search('name="csrf_token" value="([^"]+)"', html).group(1)
    response = client.post("/login", base_url=ORIGIN, headers={"Referer": ORIGIN + "/login"},
                           data={"email": DEMO_EMAIL, "password": DEMO_PASSWORD, "csrf_token": token})
    assert response.status_code == 401
    with client.session_transaction(base_url=ORIGIN) as sess:
        sess["_user_id"] = uid
        sess["organization_id"] = oid
    assert client.get("/api/profile", base_url=ORIGIN).status_code == 401
    result = app.test_cli_runner().invoke(args=["check-production"])
    assert result.exit_code == 1
    for name in ("Demo accounts", "Redis", "PostgreSQL"):
        assert name in result.output
    for sensitive in (DEMO_EMAIL, DEMO_PASSWORD, app.secret_key):
        assert sensitive not in result.output
