"""Run the bundled receipt importer for an explicitly configured Joju origin."""
import os
import re
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from urllib.parse import urlsplit


def configured_host(origin):
    if re.fullmatch(r"https://[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]{1,5})?", origin) and ".." not in origin:
        parsed = urlsplit(origin)
        try:
            if parsed.port != 0 and not parsed.hostname.rstrip(".").endswith(".invalid"):
                return parsed.netloc
        except ValueError:
            pass
    raise SystemExit("Set PUBLIC_URL to the exact HTTPS origin of the Joju installation that issued your key.")


def main():
    host = configured_host(os.getenv("PUBLIC_URL", ""))
    path = Path(__file__).resolve().parents[1] / "app/static/api/receipt_inbox.py"
    spec = spec_from_file_location("joju_receipt_importer", path)
    importer = module_from_spec(spec)
    spec.loader.exec_module(importer)
    importer.UPLOAD_HOST = host
    return importer.main()


if __name__ == "__main__":
    raise SystemExit(main())
