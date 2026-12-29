"""Language URLs shared by search metadata and the public sitemap."""

from flask import current_app, has_app_context, request

ORIGIN = "https://joju.ch"
UNCONFIGURED_ORIGIN = "https://joju.invalid"
DEFAULT_LANGUAGE = "de"
PUBLIC_PAGES = {
    "pages.home": "/",
    "pages.free": "/free",
    "discovery.qr_example": "/qr-invoice",
    "discovery.vat": "/vat-calculator",
    "discovery.reminder": "/payment-reminder",
    "discovery.work_report": "/work-report",
    "integrations.docs": "/api-docs",
    "automations.recipes": "/automation-recipes",
    "receipt_intake.guide": "/receipt-inbox",
}


def public_origin():
    """Never derive a URL for a credential, link or tool from an incoming Host."""
    if not has_app_context():
        return ORIGIN  # Offline tools for the hosted deployment
    return current_app.config.get("PUBLIC_URL") or UNCONFIGURED_ORIGIN


def is_public_origin_request():
    origin = current_app.config.get("PUBLIC_URL")
    return bool(origin and origin.startswith("https://") and request.host_url.rstrip("/") == origin)


def public_path(endpoint, lang):
    if endpoint == "pages.home":
        return f"/{lang}/"
    return f"{PUBLIC_PAGES[endpoint]}?lang={lang}"


def public_url(endpoint, lang):
    return public_origin() + public_path(endpoint, lang)
