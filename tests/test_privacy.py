"""Privacy contact never needs a Joju login or discloses a user's existence."""

from datetime import timedelta

import pytest
from playwright.sync_api import expect

from admin_fixtures import ADMIN_PASSWORD, login_admin
from app import create_app
from app.extensions import db
from app.models import AdminEvent, User, utcnow
from app.trust import ContactRequest, PublicOperator, purge_contacts


@pytest.fixture
def website():
    app = create_app({
        "TESTING": True, "ADMIN_EMAIL": "private@example.test", "SECRET_KEY": "isolated" * 8,
        "SESSION_COOKIE_SECURE": False, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False, "SMTP_HOST": None,
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def test_publishing_requires_owner_password_and_confirmation(website):
    viewer = website.test_client()
    owner = login_admin(website)
    publication = "/admin/privacy/publish"
    data = {"name": "Example <b>AG</b>", "address": "Testweg 1, Bern, Switzerland",
            "contact": "info@example.test", "password": ADMIN_PASSWORD}
    assert viewer.get("/admin/privacy").location == "/admin/login"
    assert viewer.post(publication, data=data).status_code == 403
    assert owner.post(publication, data=data).status_code == 400
    data["confirm"] = "yes"
    assert owner.post(publication, data={**data, "password": "wrong"}).status_code == 303
    assert owner.post(publication, data={**data, "contact": "invalid"}).status_code == 303
    with website.app_context():
        assert not PublicOperator.query.count()
    assert owner.post(publication, data=data).status_code == 303
    assert owner.post(publication, data={**data, "address": "Second Street"}).status_code == 303
    for lang in ("de", "en", "fr", "it"):
        body = viewer.get("/privacy?lang=" + lang).text
        assert f'lang="{lang}"' in body and "Example &lt;b&gt;AG&lt;/b&gt;" in body
        assert "info@example.test" in body and "Second Street" in body
        assert "private@example.test" not in body and ADMIN_PASSWORD not in body
        assert "presence.js" not in body and "Testweg" not in body
    with website.app_context():
        assert PublicOperator.query.count() == 1
        assert AdminEvent.query.filter_by(action="operator_published").count() == 2


def test_public_request_is_private_and_expires(website):
    visitor = website.test_client()
    owner = login_admin(website)
    path = "/privacy/contact?lang=de"
    data = {"topic": "delete", "email": "person@example.test"}
    for invalid in ({"email": "bad"}, {"topic": "other"}):
        assert visitor.post(path, data={**data, **invalid}).status_code == 422
    assert visitor.post(path, data={**data, "email": "x" * 2300}).status_code == 413
    assert visitor.post(path, json=data).status_code == 415
    received = visitor.post(path, data=data)
    assert received.status_code == 303 and received.location == "/privacy?lang=de#contact"
    page = visitor.get(received.location)
    assert "Anfrage erhalten" in page.text and "person@" not in page.text
    assert "Anfrage erhalten" not in visitor.get(received.location).text
    assert "person@" not in owner.get("/admin/").text
    assert "awaiting review (1)" in owner.get("/admin/").text
    assert "person@example.test" in owner.get("/admin/privacy").text
    with website.app_context():
        assert User.query.count() == 0
        request_id = ContactRequest.query.one().id
        db.session.add(ContactRequest(email="old@example.test", language="fr", topic="access",
                                      created_at=utcnow()-timedelta(days=31)))
        db.session.commit()
        purge_contacts()
        db.session.commit()
        assert ContactRequest.query.one().id == request_id
    for client, status in ((visitor, 403), (owner, 303), (owner, 404)):
        assert client.post("/admin/privacy/close", data={"entry": request_id}).status_code == status
    assert "person@example.test" not in owner.get("/admin/privacy").text
    with visitor.session_transaction() as state:
        state["demo_token"] = "temporary"
    assert visitor.post(path, data=data).status_code == 403
    assert 'name="topic"' not in visitor.get("/privacy").text


def test_privacy_request_has_csrf_and_rate_limit(website):
    site = create_app({"TESTING": True, "ADMIN_EMAIL": "private@example.test", "SECRET_KEY": "test",
                       "SESSION_COOKIE_SECURE": False, "SQLALCHEMY_DATABASE_URI": "sqlite://",
                       "RATELIMIT_ENABLED": True, "RATELIMIT_STORAGE_URI": "memory://"})
    with site.app_context():
        db.create_all()
    viewer = site.test_client()
    body = {"email": "request@example.test", "topic": "contact"}
    path = "/privacy/contact"
    assert viewer.post(path, data=body).status_code == 400
    token = viewer.get("/privacy").text.split('name="csrf_token" value="', 1)[1].split('"', 1)[0]
    for _ in range(3):
        assert viewer.post(path, data={**body, "csrf_token": token}).status_code == 303
    assert viewer.post(path, data={**body, "csrf_token": token}).status_code == 429
    with site.app_context():
        db.engine.dispose()


@pytest.mark.parametrize("width", [320, 1366])
def test_privacy_browser(page, live_url, width):
    page.set_viewport_size({"width": width, "height": 740})
    page.goto(live_url + "/register?lang=en")
    page.locator(".legal-links").get_by_role("link", name="Privacy policy").click()
    page.wait_for_url("**/privacy?lang=en")
    for lang in ("fr", "de", "it", "en"):
        page.locator(".site-lang select").select_option(lang)
        page.wait_for_url("**/privacy?lang=" + lang)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_label("Email address").fill("privacy@example.test")
    page.get_by_role("button", name="Request a reply").click()
    expect(page.get_by_role("status")).to_contain_text("We received your request")
    assert "privacy@example.test" not in page.url


@pytest.mark.parametrize("topic", ["support", "feedback", "hosting", "security"])
def test_deployment_preserves_inbox_and_blocks_republication(website, topic):
    website.config.update(OPERATOR_NAME="Operator", OPERATOR_ADDRESS="Example Street",
                          OPERATOR_CONTACT="info@example.test")
    owner = login_admin(website)
    visitor = website.test_client()
    assert visitor.post("/privacy/contact", data={"email": "visitor@example.test",
                                                 "topic": topic}).status_code == 303
    inbox = owner.get("/admin/privacy").text
    assert "visitor@example.test" in inbox and "info@example.test" in inbox
    assert "/admin/privacy/publish" not in inbox
    data = dict(confirm="yes", password=ADMIN_PASSWORD, name="Example", address="Example Street",
                contact="alternate@example.test")
    assert owner.post("/admin/privacy/publish", data=data).status_code == 403
    with website.app_context():
        assert PublicOperator.query.count() == 0
