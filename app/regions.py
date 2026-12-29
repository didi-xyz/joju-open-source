"""Optional country hint for public copy, editable defaults and presence totals."""

import re

from flask import current_app, request

from .i18n import COUNTRY_CODES


def visitor_country():
    """Only use a country header explicitly set and overwritten by the trusted proxy."""
    config = current_app.config
    header = config.get("TRUSTED_COUNTRY_HEADER") or ""
    if not config.get("TRUST_PROXY") or not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", header):
        return None
    value = request.headers.get(header, "").strip()
    if len(value) != 2 or not value.isascii():
        return None
    code = value.upper()
    return code if code in COUNTRY_CODES else None
