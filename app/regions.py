"""Market hint for public copy and editable defaults only."""

from flask import current_app, request

from .i18n import COUNTRY_CODES


def visitor_country():
    """Use Render's Cloudflare country hint without collecting or looking up IPs."""
    config = current_app.config
    if not (config.get("TRUST_PROXY") and config.get("RENDER_EXTERNAL_HOSTNAME")
            and request.headers.get("CF-Ray")):
        return None
    code = request.headers.get("CF-IPCountry", "").strip().upper()
    return code if code in COUNTRY_CODES else None
