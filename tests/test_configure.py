"""First-run settings are generated in disposable directories only."""
import os
import re
import shutil
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values

from tools.configure import configure


@pytest.mark.parametrize("production", [False, True])
def test_fresh_settings_are_private_and_never_overwritten(tmp_path, production):
    root = Path(__file__).resolve().parents[1]
    shutil.copyfile(root / ".env.example", tmp_path / ".env.example")
    configure(tmp_path, production)
    path = tmp_path / ".env"
    first = path.read_bytes()
    env = dotenv_values(path, interpolate=False)
    assert env["APP_ENV"] == ("production" if production else "development")
    assert env["DEMO_MODE"] == ("false" if production else "true")
    assert env["COMPOSE_PROJECT_NAME"] == ("joju-production" if production else "joju")
    assert env["POSTGRES_USER"] != env["POSTGRES_ADMIN_USER"]
    secrets = {env[key] for key in ("SECRET_KEY", "MAILBOX_KEY", "POSTGRES_PASSWORD", "POSTGRES_ADMIN_PASSWORD")}
    assert len(secrets) == 4 and all(re.fullmatch("[0-9a-f]{64}", key) for key in secrets)
    assert not any(env.get(key) for key in ("PUBLIC_URL", "ADMIN_EMAIL", "OPERATOR_NAME",
                                             "OPERATOR_ADDRESS", "OPERATOR_CONTACT", "LEGAL_REVIEWED_VERSION",
                                             "TRUSTED_COUNTRY_HEADER", "OPENAI_API_KEY", "SMTP_HOST",
                                             "SMTP_USERNAME", "SMTP_FROM", "SMTP_PASSWORD",
                                             "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
                                             "MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"))
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(SystemExit, match="already exists"):
        configure(tmp_path, not production)
    assert path.read_bytes() == first


def test_incomplete_example_does_not_write_a_partial_environment(tmp_path):
    (tmp_path / ".env.example").write_text("SECRET_KEY=\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="Missing keys"):
        configure(tmp_path)
    assert not (tmp_path / ".env").exists()
