"""Serve the same instance-bound examples in downloads and the developer portal."""
import re
from pathlib import Path
from urllib.parse import urlsplit

from flask import abort

from .public_urls import public_origin

DIRECTORY = Path(__file__).parent / "static" / "api"
SNIPPETS = {
    "curl": "quickstart.sh", "powershell": "quickstart.ps1",
    "flow-curl": "flows/invoice.sh", "flow-python": "flows/invoice.py",
    "flow-ps": "flows/invoice.ps1", "flow-js": "flows/invoice.mjs",
    "flow-php": "flows/invoice.php", "flow-csharp": "flows/invoice.cs",
    "verify-webhook": "verify_webhook.py", "delivery-python": "delivery.py",
    "delivery-powershell": "delivery.ps1",
}
DOWNLOADS = frozenset(SNIPPETS.values()) | {
    "joju_files.py", "joju_mcp.py", "joju_reconcile.py", "joju_weekly.json",
    "receipt_inbox.py", "store_orders.py",
    *(f"postman/joju-{mode}.postman_{kind}.json"
      for mode in ("production", "sandbox") for kind in ("collection", "environment")),
}


def example_host():
    # Executable examples include shell commands. Never interpolate an HTTP
    # Host header, arbitrary path, credentials, or shell metacharacters.
    origin = public_origin()
    if not re.fullmatch(r"https://[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]{1,5})?", origin) or ".." in origin:
        abort(503)
    try:
        parsed = urlsplit(origin)
        if parsed.port == 0:
            abort(503)
    except ValueError:
        abort(503)
    return parsed.netloc


def example_source(filename):
    if filename not in DOWNLOADS:
        abort(404)
    # Source checkouts use a reserved, non-routable name until rendered.
    return (DIRECTORY / filename).read_text(encoding="utf-8").replace("joju.invalid", example_host())
