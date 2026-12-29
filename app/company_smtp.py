"""Authenticated submission through a workspace's mailbox. No platform SMTP fallback."""
import base64
from contextlib import contextmanager
import hashlib
import hmac
from ipaddress import ip_address, ip_network
import re
import smtplib
import socket
import ssl
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from flask import current_app

from .public_urls import public_origin


def vault(oid):
    # Distinct encryption keys per workspace. Rotating the installation secret
    # invalidates stored credentials, requiring a fresh connection.
    secret = current_app.config.get("MAILBOX_KEY") or current_app.secret_key
    key = hmac.digest(secret.encode(), f"joju:mailbox:v1:{oid}".encode(), hashlib.sha256)
    return Fernet(base64.urlsafe_b64encode(key))


def destination(host):
    """Resolve once and connect to that exact address, keeping the TLS hostname."""
    if (len(host) > 253 or not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith((".internal", ".localhost", ".local", ".localdomain", ".arpa"))):
        raise ValueError("Enter your provider’s public SMTP hostname.")
    # IPv4 only. Avoid IPv6 transition mechanisms and DNS rebinding.
    rows = socket.getaddrinfo(host + ".", None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    addresses = [ip_address(row[4][0]) for row in rows]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or ip in ip_network("168.63.129.16/32") for ip in addresses):
        raise ValueError("Use a public SMTP service.")
    return str(addresses[0])


class _Submission(smtplib.SMTP):
    def __init__(self, host, port, context):
        self.address = destination(host)
        self.context = context
        super().__init__(host, port, local_hostname=urlsplit(public_origin()).hostname, timeout=8)

    def _get_socket(self, host, port, timeout):
        sock = socket.create_connection((self.address, port), timeout)
        if port == 465:
            return self.context.wrap_socket(sock, server_hostname=host)
        return sock


@contextmanager
def authenticated(box):
    if box.port not in (465, 587):
        raise ValueError("Use port 465 or 587.")
    secret = vault(box.organization_id).decrypt(box.credential.encode()).decode()
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    server = _Submission(box.host, box.port, context)
    try:
        if box.port == 587:
            server.starttls(context=context)
        # smtplib also returns 503 ("already authenticated") as success. Each
        # submission has a fresh connection and must prove its own credentials.
        code, _ = server.login(box.address, secret)
        if code != 235:
            raise smtplib.SMTPAuthenticationError(code, b"Login not confirmed.")
        yield server
    finally:
        # A missing QUIT response cannot change the result of DATA.
        server.close()
