"""A single, signed Standard Webhooks 1.0 request without cookies or redirects."""

import base64
import hashlib
import hmac
import secrets
import socket
import ssl
from http.client import HTTPSConnection
from threading import Timer
from time import time
from urllib.parse import urlsplit

from .company_smtp import destination
from .public_urls import public_origin


def new_secret():
    return "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode("ascii")


def sign_headers(secret: str, event_id: str, body: bytes, timestamp: int):
    """The timestamp is for this attempt. Event ID and payload are stable across retries."""
    key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    content = f"{event_id}.{timestamp}.".encode("ascii") + body
    signature = hmac.digest(key, content, hashlib.sha256)
    return {
        "webhook-id": event_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": "v1," + base64.b64encode(signature).decode("ascii"),
    }


def target(url):
    """Resolve only public IPv4 destinations and keep the approved IP for this connection."""
    if (not url or len(url) > 2048 or not url.isascii() or not url.isprintable()
            or any(char in url for char in (" ", "#", "\\"))):
        raise ValueError("Invalid callback address")
    parts = urlsplit(url)
    host = parts.hostname or ""
    own_host = urlsplit(public_origin()).hostname
    if (parts.scheme != "https" or parts.netloc.lower() not in (host, f"{host}:443")
            or host == own_host or host.endswith(f".{own_host}")
            or host == "joju.ch" or host.endswith(".joju.ch")):
        raise ValueError("Invalid callback address")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return host, path, destination(host)


def _interrupt(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _Connection(HTTPSConnection):
    """Never resolve a hostname a second time or use proxy settings from the environment."""

    def __init__(self, host, address):
        self.address = address
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        super().__init__(host, timeout=5, context=context)

    def connect(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
            raw.settimeout(self.timeout)
            raw.connect((self.address, 443))
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def post(url, secret, event_id, body):
    host, path, address = target(url)
    client = _Connection(host, address)
    try:
        client.connect()
        # Limit slow-drip headers as well as idle socket reads. Never read response bodies.
        deadline = Timer(7, _interrupt, (client.sock,))
        deadline.daemon = True
        deadline.start()
        try:
            headers = sign_headers(secret, event_id, body, int(time()))
            headers.update({"Content-Type": "application/json", "User-Agent": "Joju-Webhooks/1.0",
                            "Connection": "close"})
            client.request("POST", path, body=body, headers=headers)
            with client.getresponse() as response:
                return response.status
        finally:
            deadline.cancel()
    finally:
        client.close()
