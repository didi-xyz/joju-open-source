"""Create a fresh .env without connecting to services or replacing secrets."""
import argparse
import os
import secrets
from pathlib import Path


def configure(root, production=False):
    values = {name: secrets.token_hex(32) for name in (
        "SECRET_KEY", "MAILBOX_KEY", "POSTGRES_PASSWORD", "POSTGRES_ADMIN_PASSWORD",
    )}
    values.update(APP_ENV="production" if production else "development",
                  DEMO_MODE="false" if production else "true",
                  COMPOSE_PROJECT_NAME="joju-production" if production else "joju")
    lines = (root / ".env.example").read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        key, _, _ = line.partition("=")
        if key in values:
            lines[i] = f"{key}={values.pop(key)}"
    if values:
        raise SystemExit("Missing keys in .env.example. Check the version of this checkout.")
    try:
        fd = os.open(root / ".env", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise SystemExit("An .env already exists. Kept your settings.") from None
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
        file.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production", action="store_true",
                        help="Use a separate Compose project and disable the development seed.")
    args = parser.parse_args()
    configure(Path(__file__).resolve().parents[1], args.production)
    if args.production:
        print("Created a production .env. Complete the settings in docs/SELF_HOSTING.md before starting.")
    else:
        print("Created .env for local demo use.")
