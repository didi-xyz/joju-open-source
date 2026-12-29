"""Verify a Joju webhook before queuing work. Python 3.10+, standard library."""

import base64
import hashlib
import hmac
import json
import re
import time


def verify_webhook(headers, raw_body: bytes, secret: str, *, now=None):
    """Supply the untouched request bytes, headers and this endpoint's signing secret."""
    names = {key.lower(): value for key, value in headers.items()}
    event_id = names.get("webhook-id", "")
    stamp = names.get("webhook-timestamp", "")
    signatures = names.get("webhook-signature", "")
    if not re.fullmatch(r"evt_[a-f0-9]{32}", event_id):
        raise ValueError("Invalid event ID")
    if not re.fullmatch(r"[0-9]{1,12}", stamp):
        raise ValueError("Invalid timestamp")
    if abs(int(time.time() if now is None else now) - int(stamp)) > 300:
        raise ValueError("Timestamp outside tolerance")
    if not secret.startswith("whsec_"):
        raise ValueError("Invalid signing secret")
    key = base64.b64decode(secret[6:], validate=True)
    if len(key) != 32:
        raise ValueError("Invalid signing secret")
    payload = f"{event_id}.{stamp}.".encode("ascii") + raw_body
    digest = hmac.digest(key, payload, hashlib.sha256)
    expected = "v1," + base64.b64encode(digest).decode("ascii")
    if not signatures.isascii() or not any(hmac.compare_digest(expected, sig) for sig in signatures.split()):
        raise ValueError("Invalid signature")
    event = json.loads(raw_body)
    if not isinstance(event, dict) or event.get("id") != event_id:
        raise ValueError("Mismatched event ID")
    return event
