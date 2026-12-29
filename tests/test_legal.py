"""Public information, affirmative agreement, data access and release gates."""
import json
import re
from io import BytesIO
from zipfile import ZipFile

import pytest

from app import agreements
from app.agreements import Acceptance, edition
from app.extensions import db
from app.legal_text import DOCUMENTS
from app.models import EmailChallenge, User
from app.trust import PublicOperator, operator_details
from test_account_data import delete
from test_backend import app, register  # noqa: F401
from test_production import ORIGIN, build  # noqa: F401
from test_verification import SIGNUP, mailbox  # noqa: F401


def test_no_agreement_no_verification(mailbox):
    site, letters = mailbox
    client = site.test_client()
    for submitted in ({}, {"accept_terms": "on"}, {"accept_terms": edition(False)}):
        assert client.post("/register", data={**SIGNUP, **submitted}).status_code == 422
    assert letters == []
    with site.app_context():
        assert not (Acceptance.query.count() or User.query.count() or EmailChallenge.query.count())


def test_material_change_during_email_verification(mailbox, monkeypatch):
    site, letters = mailbox
    client = site.test_client()
    verify = client.post("/register", data={**SIGNUP, "accept_terms": edition()})
    with site.app_context():
        assert not Acceptance.query.count()
    monkeypatch.setattr(agreements, "DPA", "next")
    client.post(verify.location, data={"code": letters[0][1]})
    with site.app_context():
        assert not User.query.count() and not Acceptance.query.count()


def test_account_history_new_edition_export_and_closure(app, monkeypatch):
    app.config["LEGAL_REVIEWED_VERSION"] = edition()
    c = register(app)
    original = edition()
    with app.app_context():
        row = Acceptance.query.one()
        assert row.user_id == User.query.one().id and row.accepted_at
        assert (row.terms_version, row.dpa_version) == (agreements.TERMS, agreements.DPA)
    monkeypatch.setattr(agreements, "DPA", "new-edition")
    app.config["LEGAL_REVIEWED_VERSION"] = edition()
    response = c.get("/settings")
    assert response.status_code == 303 and response.location.startswith("/review-terms")
    assert c.get(response.location).status_code == 200
    assert c.get("/api/profile").json["code"] == "terms_required"
    assert c.post("/review-terms", data={"accept_terms": original}).status_code == 422
    assert c.post("/review-terms").status_code == 422
    assert c.get("/privacy").status_code == c.get("/account").status_code == 200
    archive = c.post("/account/export")
    with ZipFile(BytesIO(archive.data)) as bundle:
        entries = json.loads(bundle.read("Account/profile.json"))["agreements"]
        assert len(entries) == 1 and entries[0]["dpa_version"] != agreements.DPA
    for _ in range(2):
        assert c.post("/review-terms", data={"accept_terms": edition()}).status_code == 303
    assert c.get("/api/profile").status_code == 200
    with app.app_context():
        assert Acceptance.query.count() == 2
    monkeypatch.setattr(agreements, "TERMS", "changed-again")
    app.config["LEGAL_REVIEWED_VERSION"] = edition()
    assert delete(c).status_code == 303
    with app.app_context():
        assert not Acceptance.query.count()


def test_legacy_account_no_assumed_acceptance(app):
    client = register(app)
    with app.app_context():
        Acceptance.query.delete()
        db.session.commit()
    assert client.get("/api/profile").status_code == 200
    app.config["LEGAL_REVIEWED_VERSION"] = edition()
    assert client.get("/api/profile").status_code == 403
    assert client.post("/review-terms", data={"accept_terms": edition()}).status_code == 303
    assert client.get("/api/profile").status_code == 200
    with app.app_context():
        assert Acceptance.query.one().dpa_version == agreements.DPA


def test_operator_release_and_logging(build, caplog):
    site = build(PROPAGATE_EXCEPTIONS=False, LEGAL_REVIEWED_VERSION="", OPERATOR_COUNTRY="CH",
                 OPERATOR_WEBSITE=ORIGIN)
    with site.app_context():
        db.create_all()
        assert operator_details() is None
        result = site.test_cli_runner().invoke(args=["check-production"])
        assert "LEGAL_REVIEWED_VERSION" in result.output and "OPERATOR_ADDRESS" in result.output
        db.session.add(PublicOperator(id=1, name="Test Person", address="Testgasse 1", contact="public@example.org"))
        db.session.commit()
        site.config.update(LEGAL_REVIEWED_VERSION=edition(), OPERATOR_WEBSITE="javascript:alert(1)")
        assert operator_details() is None
        site.config.update(OPERATOR_WEBSITE=ORIGIN)
        assert operator_details()["name"] == "Test Person"
        result = site.test_cli_runner().invoke(args=["check-production"])
        assert "LEGAL_REVIEWED_VERSION" not in result.output and "OPERATOR_ADDRESS" not in result.output

    @site.get("/synthetic/<token>")
    def example(token):
        raise RuntimeError("mail-secret")

    client = site.test_client()
    body = client.get("/impressum?lang=de", base_url=ORIGIN).text
    assert "Test Person" in body and "Schweiz" in body and "draft-label" not in body
    assert client.get("/synthetic/private-token", base_url=ORIGIN).status_code == 500
    assert "endpoint=example" in caplog.text
    assert "private-token" not in caplog.text and "mail-secret" not in caplog.text
    with site.app_context():
        db.engine.dispose()


@pytest.mark.parametrize("index,lang", list(enumerate(("en", "de", "fr", "it"))))
def test_localized_pages_and_unchecked_registration(app, index, lang):
    client = app.test_client()
    for slug, content in DOCUMENTS.items():
        res = client.get(f"/{slug}?lang={lang}")
        assert res.status_code == 200 and content[0][index] in res.text
        assert 'id="contact"' in res.text and "presence.js" not in res.text
        assert "draft-label" in res.text and len(content) > 2
        assert all(len(head) == len(text) == 4 and text[index] for head, text in content[1:])
    for url in ("/", "/register", "/login"):
        body = client.get(f"{url}?lang={lang}", follow_redirects=True).text
        assert "page-count" not in body and "How we count visits" not in body
        nav = body.split('class="legal-links"', 1)[1].split("</nav>")[0]
        for page in DOCUMENTS:
            assert f'/{page}?lang={lang}' in nav
        assert f'/privacy?lang={lang}#contact' in nav
    body = client.get("/register?lang=" + lang).text
    checkbox = re.search(r'<input [^>]*name="accept_terms"[^>]*>', body)[0]
    assert "required" in checkbox and "checked" not in checkbox and edition() in checkbox
    assert "legal-check" in body and f'/privacy?lang={lang}' in body.split("legal-links")[0]


def test_legal_pages_small_screen_and_dark_mode(page, live_url):
    page.set_viewport_size({"width": 320, "height": 700})
    page.emulate_media(color_scheme="dark")
    for lang in ("de", "en", "fr", "it"):
        for slug in (*DOCUMENTS, "register"):
            page.goto(f"{live_url}/{slug}?lang={lang}")
            page.evaluate("document.fonts.ready")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (lang, slug)
            assert page.locator(".legal-links a").count() == 6
            if slug == "register":
                assert not page.locator("input[name=accept_terms]").is_checked()


def test_invited_staff_accept_terms_only(app):
    from test_invitations import accept, invite

    app.config.update(LEGAL_REVIEWED_VERSION=edition(), SMTP_HOST=None)
    owner = register(app)
    token, _ = invite(owner, address="employee@example.org", role="editor", permissions=["receipts"])
    employee = app.test_client()
    form = {"token": token, "name": "Employee", "password": "example-password"}
    assert employee.post("/invite/accept", json=form).status_code == 422
    assert accept(employee, token) == "/receipts"
    assert employee.get("/receipts").status_code == 200
    with app.app_context():
        uid = User.query.filter_by(email="employee@example.org").one().id
        evidence = Acceptance.query.filter_by(user_id=uid).one()
        assert evidence.terms_version == agreements.TERMS and evidence.dpa_version is None


def test_published_operator_origin_and_language_isolation(build, monkeypatch):
    monkeypatch.delenv("LEGAL_REVIEWED_VERSION", raising=False)
    origin = "https://billing.example.org"
    app = build(PUBLIC_URL=origin, OPERATOR_COUNTRY="CH", OPERATOR_NAME="Test Operator",
                OPERATOR_CONTACT="contact@example.test", OPERATOR_ADDRESS="New Street 2", OPERATOR_WEBSITE="")
    with app.app_context():
        db.create_all()
        assert not agreements.approved()
        assert operator_details()["name"] == "Test Operator"
        app.config["LEGAL_REVIEWED_VERSION"] = edition()
        db.session.add(PublicOperator(id=1, name="Former operator", address="Old Street",
                                      contact="previous@example.org"))
        db.session.commit()
    try:
        client = app.test_client()
        for language in ("de", "fr", "it", "en"):
            for page in DOCUMENTS:
                result = client.get(f"/{page}?lang={language}", base_url=origin)
                assert result.status_code == 200 and "draft-label" not in result.text
                assert "Test Operator" in result.text and "New Street 2" in result.text
                assert f'href="{origin}"' in result.text
                assert 'href="mailto:contact@example.test"' in result.text
                for old in ("Former operator", "Old Street", "previous@example.org", "noreply@", "/privacy/contact"):
                    assert old not in result.text
                assert 'class="operator-processing"' not in result.text
                assert f'/privacy?lang={language}#contact' in result.text
        with app.app_context():
            for bad in ("no-reply@example.org", "do.not.reply+mail@example.org", "invalid"):
                app.config["OPERATOR_CONTACT"] = bad
                assert operator_details() is None
            app.config.update(OPERATOR_CONTACT="", OPERATOR_NAME="")
            assert operator_details() is None
            assert PublicOperator.query.one().name == "Former operator"
    finally:
        with app.app_context():
            db.engine.dispose()


def test_independent_disclosures_and_origin(build):
    site = build(PUBLIC_URL=ORIGIN, OPERATOR_NAME="Example Host", OPERATOR_ADDRESS="Test Road",
                 OPERATOR_CONTACT="support@example.test", OPERATOR_PROCESSING="Local server <code>",
                 LEGAL_REVIEWED_VERSION=edition())
    client = site.test_client()
    for lang in ("en", "de", "fr", "it"):
        for page in ("privacy", "dpa"):
            result = client.get(f"/{page}?lang={lang}", base_url=ORIGIN)
            assert result.status_code == 200
            assert "Local server &lt;code&gt;" in result.text and "Example Host" in result.text
            article = result.text.split("<article>", 1)[1].split("</article>", 1)[0]
            assert '<a href="https://' not in article
    with site.app_context():
        site.config.update(OPERATOR_WEBSITE="https://wrong.example")
        assert operator_details() is None
        site.config.update(OPERATOR_WEBSITE="", OPERATOR_ADDRESS="")
        assert operator_details() is None


def test_production_requires_monitored_operator_email(build):
    site = build(OPERATOR_NAME="Example Host", OPERATOR_ADDRESS="Test Road",
                 OPERATOR_CONTACT="", LEGAL_REVIEWED_VERSION=edition())
    with site.app_context():
        db.create_all()
        cli = site.test_cli_runner()
        assert "OPERATOR_CONTACT" in cli.invoke(args=["check-production"]).output
        draft = site.test_client().get("/privacy?lang=en", base_url=ORIGIN).text
        assert "Contact details are pending." in draft and "draft-label" in draft
        assert "mailto:" not in draft and "Example Host" in draft
        site.config["OPERATOR_CONTACT"] = "help@example.org"
        assert "OPERATOR_CONTACT" not in cli.invoke(args=["check-production"]).output
        client = site.test_client()
        body = client.get("/privacy?lang=en", base_url=ORIGIN).text
        assert "mailto:help@example.org" in body and 'name="topic"' not in body
        from app.trust import ContactRequest
        guest = client.get("/free?lang=en", base_url=ORIGIN)
        token = re.search(r'name="csrf-token" content="([^"]+)"', guest.text)[1]
        data = dict(email="visitor@example.org", topic="support", csrf_token=token)
        assert client.post("/privacy/contact", base_url=ORIGIN, data=data,
                           headers={"Referer": ORIGIN + "/privacy"}).status_code == 404
        assert not ContactRequest.query.count()
        db.session.remove()
        db.engine.dispose()
