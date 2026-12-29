"""Check one Joju deployment with anonymous requests and an in-memory sample PDF."""
import argparse
import json
import re
from http.cookiejar import CookieJar
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    Request,
    build_opener,
)

from pypdf import PdfReader


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _check_origin(origin):
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if not re.fullmatch(rf"https://(?:{label}\.)+{label}(?::[0-9]{{1,5}})?|http://127\.0\.0\.1:[0-9]{{1,5}}", origin):
        raise ValueError("Use the HTTPS site origin or http://127.0.0.1:PORT without a trailing slash.")
    if urlsplit(origin).port == 0:
        raise ValueError("Invalid port.")


def verify(origin, public_url=None):
    _check_origin(origin)
    live = origin.startswith("https:")
    if public_url is not None:
        _check_origin(public_url)
        if live and not public_url.startswith("https:"):
            raise ValueError("Use an HTTPS public URL for a hosted service.")
    elif live:
        public_url = origin
    cookies = CookieJar()
    opener = build_opener(NoRedirects, HTTPCookieProcessor(cookies))

    def fetch(path, *, status=200, body=None, token=None):
        headers = {"Referer": origin + "/free?lang=en"}
        if token is not None:
            headers["X-CSRFToken"] = token
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = Request(origin + path, data=body, headers=headers)
        try:
            response = opener.open(req, timeout=40)
        except HTTPError as exc:
            response = exc
        with response:
            if response.status != status:
                raise RuntimeError(f"{path} returned HTTP {response.status}, expected {status}")
            if live and not response.headers.get("Strict-Transport-Security"):
                raise RuntimeError(f"{path} is missing HSTS")
            if "no-store" not in response.headers.get("Cache-Control", ""):
                raise RuntimeError(f"{path} is missing no-store")
            return response.read()

    if json.loads(fetch("/healthz")).get("status") != "ok":
        raise RuntimeError("Database health check failed")
    for language in ("de", "fr", "it", "en"):
        page = fetch(f"/{language}/").decode()
        canonical = re.findall(r'<link rel="canonical" href="([^"]+)"', page)
        # A local demo can advertise a separate public origin. Never fetch it.
        if public_url is None and len(canonical) == 1:
            public_url = canonical[0].removesuffix(f"/{language}/")
            _check_origin(public_url)
        if f'<html lang="{language}">' not in page or canonical != [f"{public_url}/{language}/"]:
            raise RuntimeError(f"Incorrect homepage language or canonical URL for {language}")
        for path in ("/free", "/login", "/api-docs"):
            if f'href="{path}?lang={language}"' not in page:
                raise RuntimeError(f"Missing {language} link for {path}")
        if live and "demo-button" in page:
            raise RuntimeError("Demo sign-in is visible")
    if b"Invoice API" not in fetch("/api-docs?lang=en"):
        raise RuntimeError("Public API documentation is missing")
    for path in ("/api/v1/invoices/1", "/api/receipts"):
        fetch(path, status=401)
    print("Database health, localized pages, public guide and anonymous access checks passed.")

    form = fetch("/free?lang=en")
    if live and not any(c.secure and c.has_nonstandard_attr("HttpOnly") for c in cookies):
        raise RuntimeError("Secure HttpOnly cookie is missing")
    match = re.search(rb'name="csrf-token" content="([^"]+)"', form)
    if not match:
        raise RuntimeError("The guest form is missing its CSRF token")
    token = match[1].decode()
    sample = json.dumps({
        "number": "JOJU-CHECK", "language": "en", "currency": "CHF",
        "business": {"name": "Joju Example"}, "customer": {"name": "Sample Customer"},
        "items": [{"name": "Example work", "price": "25", "quantity": "2", "tax": "0"}],
    }).encode()
    fetch("/free/preview", body=sample, status=400)
    preview = json.loads(fetch("/free/preview", body=sample, token=token))
    if preview["totals"]["total"] != "50.00":
        raise RuntimeError("Incorrect invoice preview total")
    data = fetch("/free/pdf", body=sample, token=token)
    pdf = PdfReader(BytesIO(data))
    if len(pdf.pages) != 1 or "JOJU-CHECK" not in pdf.pages[0].extract_text():
        raise RuntimeError("Unexpected guest invoice PDF")
    print("CSRF, guest preview and single-page invoice PDF checks passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Service origin without a trailing slash")
    parser.add_argument("--public-url", help="Expected PUBLIC_URL when testing a different service hostname")
    args = parser.parse_args()
    verify(args.origin, args.public_url)
