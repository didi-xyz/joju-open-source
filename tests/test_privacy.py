"""Public operator contact, legacy retention and absence of site-wide administration."""

from datetime import timedelta

import pytest
from playwright.sync_api import expect

from app import create_app
from app.extensions import db
from app.models import utcnow
from app.trust import ContactRequest, PublicOperator, purge_contacts


@pytest.fixture
def website():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "isolated" * 8, "SESSION_COOKIE_SECURE": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False,
        "PUBLIC_URL": "https://billing.example.org", "OPERATOR_NAME": "Example <b>AG</b>",
        "OPERATOR_ADDRESS": "Testweg 1", "OPERATOR_CONTACT": "help+privacy@example.test",
        "SMTP_HOST": None, "SMTP_FROM": "system@example.test",
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def test_only_public_contact_details_are_shown(website):
    viewer = website.test_client()
    for lang in ("de", "en", "fr", "it"):
        body = viewer.get("/privacy?lang=" + lang).text
        assert f'lang="{lang}"' in body and "Example &lt;b&gt;AG&lt;/b&gt;" in body
        assert 'href="mailto:help%2Bprivacy@example.test"' in body and "Testweg 1" in body
        assert "system@example.test" not in body and "presence.js" not in body
        assert "/privacy/contact" not in body and 'name="topic"' not in body
    with website.app_context():
        assert not PublicOperator.query.count() and not ContactRequest.query.count()


def test_unconfigured_installation_does_not_publish_system_sender(website):
    website.config.update(OPERATOR_NAME="", OPERATOR_ADDRESS="", OPERATOR_CONTACT="")
    body = website.test_client().get("/privacy?lang=en").text
    assert "Draft for review" in body and "Contact details are pending." in body
    assert "system@example.test" not in body and "mailto:" not in body


def test_no_platform_admin_or_public_contact_collection(website):
    viewer = website.test_client()
    assert not any(rule.rule.startswith("/admin") for rule in website.url_map.iter_rules())
    assert viewer.get("/admin/login").status_code == 404
    data = {"email": "visitor@example.test", "topic": "privacy"}
    for path in ("/admin/privacy/publish", "/privacy/contact", "/presence"):
        assert viewer.post(path, data=data).status_code == 404
    with website.app_context():
        assert not PublicOperator.query.count() and not ContactRequest.query.count()


def test_legacy_requests_still_expire_without_public_disclosure(website):
    with website.app_context():
        for days in (29, 30, 31):
            db.session.add(ContactRequest(email=f"day{days}@example.test", language="fr", topic="access",
                                          created_at=utcnow() - timedelta(days=days)))
        db.session.commit()
        purge_contacts()
        db.session.commit()
        assert ContactRequest.query.one().email == "day29@example.test"
    assert "day29@example.test" not in website.test_client().get("/privacy").text


@pytest.fixture
def public_contact(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://billing.example.org")
    monkeypatch.setenv("OPERATOR_NAME", "Example Organisation")
    monkeypatch.setenv("OPERATOR_ADDRESS", "Example Street 1")
    monkeypatch.setenv("OPERATOR_CONTACT", "operator@example.test")


@pytest.mark.parametrize("width", [320, 1366])
def test_privacy_browser(public_contact, page, live_url, width):
    page.set_viewport_size({"width": width, "height": 740})
    page.goto(live_url + "/register?lang=en")
    page.locator(".legal-links").get_by_role("link", name="Privacy policy").click()
    page.wait_for_url("**/privacy?lang=en")
    for lang in ("fr", "de", "it", "en"):
        page.locator(".site-lang select").select_option(lang)
        page.wait_for_url("**/privacy?lang=" + lang)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator('#contact a[href="mailto:operator@example.test"]')).to_be_visible()
        expect(page.locator("#contact form")).to_have_count(0)
    if width == 320:
        page.locator(".contact-jump").click()
        expect(page.locator("#contact")).to_be_in_viewport()
