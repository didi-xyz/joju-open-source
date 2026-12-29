"""Browser tests use a separate seeded database and a server on a free loopback port."""
from pathlib import Path
from threading import Thread

import pytest
from werkzeug.serving import make_server

from app import create_app
from app.extensions import db


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    options = dict(browser_type_launch_args)
    if Path("C:/Program Files/Google/Chrome/Application/chrome.exe").exists():
        options.setdefault("channel", "chrome")
    return options


@pytest.fixture
def hosted_origin(monkeypatch):
    """Exercise hosted branding and generated examples on the loopback server."""
    monkeypatch.setenv("PUBLIC_URL", "https://billing.example.org")


@pytest.fixture
def live_url(tmp_path, monkeypatch):
    # Browser fixtures still POST the real mailbox challenge and use CSRF.
    monkeypatch.setattr("app.verification.send_code", lambda *args: True)
    monkeypatch.setattr("app.verification._new_code", lambda: "12345678")
    app = create_app({
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'browser.db'}",
        "RATELIMIT_ENABLED": False, "DEMO_MODE": True, "SMTP_HOST": None, "TESTING": True,
        "SECRET_KEY": "local-browser-test", "SESSION_COOKIE_SECURE": False,
    })
    with app.app_context():
        db.create_all()
        result = app.test_cli_runner().invoke(args=["seed-demo"])
        assert result.exit_code == 0, result.exception
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        with app.app_context():
            db.engine.dispose()
