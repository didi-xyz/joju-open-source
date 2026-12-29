"""Only the current authorized offer can be accepted and signed exactly once."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from pypdf import PdfReader
from test_backend import app, issue, register  # noqa: F401
from test_management import workspace  # noqa: F401
from test_quote_workflow import issue_quote

from app.extensions import db
from app.models import AuditEvent, Invoice, Membership, PublicLink, utcnow
from app.quote_review import QuoteReview, QuoteSignature

URL = "/shared/quote"


def link(owner, path):
    response = owner.post(path + "/share")
    assert response.status_code == 200, response.data
    url = urlsplit(response.json["url"])
    assert url.path == URL and len(url.fragment) == 43
    return url.fragment


def signature(client, token):
    page = client.post(URL, data={"token": token})
    assert page.status_code == 200
    digest = re.search(r'name="digest" value="(\w+)"', page.text)[1]
    return {"token": token, "name": "Anna Müller", "email": "anna@example.test", "agree": "yes", "digest": digest}


def test_signer_and_owner_get_frozen_quote_and_signature(app):
    owner = register(app)
    path, doc = issue_quote(owner)
    guest = app.test_client()
    token = link(owner, path)
    shell = guest.get(URL)
    assert shell.status_code == 200 and "Studio" not in shell.text and "noindex" in shell.headers["X-Robots-Tag"]
    assert guest.get("/shared/" + token).status_code == 404
    assert owner.get(path).json["delivery_status"] == "unsent"
    data = signature(guest, token)
    assert owner.get(path).json["delivery_status"] == "viewed"
    original = guest.post(URL + "/pdf", data={"token": token})
    assert original.data.startswith(b"%PDF") and sha256(original.data).hexdigest() == data["digest"]
    assert guest.get(URL + "/sign").status_code == 405
    for bad in ({"name": " "}, {"name": "E\nF"}, {"email": "!"}, {"agree": ""}):
        assert guest.post(URL + "/sign", data={**data, **bad}).status_code == 422
    assert guest.post(URL + "/sign", data={**data, "digest": "bad"}).status_code == 409
    assert "quote_signature" not in owner.get(path).json
    confirmed = guest.post(URL + "/sign", data=data)
    assert confirmed.status_code == 200
    receipt = re.search(r'name="receipt" value="([^"]+)"', confirmed.text)[1]
    result = owner.get(path).json
    assert result["quote_decision"] == result["quote_stage"] == "accepted"
    assert result["quote_signature"]["name"] == "Anna Müller"
    assert result["quote_signature"]["email"] == data["email"]
    assert result["quote_signature"]["sha256"] == data["digest"]
    assert result["history"][0]["action"] == "quote_signed"
    assert guest.post(URL + "/sign", data=data).status_code == 409
    public = guest.post(URL, data={"token": token})
    assert b"data-sign" not in public.data and data["name"] not in public.text and data["email"] not in public.text
    assert guest.post(URL + "/pdf", data={"token": token, "receipt": receipt + "bad"}).status_code == 404
    signed = guest.post(URL + "/pdf", data={"token": token, "receipt": receipt})
    assert signed.status_code == 200
    proof = PdfReader(BytesIO(signed.data))
    assert len(proof.pages) == len(PdfReader(BytesIO(original.data)).pages) + 1
    evidence = proof.pages[-1].extract_text()
    assert data["name"] in evidence and data["email"] in evidence and data["digest"] in evidence
    route = path + "/signed-quote.pdf"
    assert guest.get(route).status_code == 401
    assert register(app, "otherten@other.test").get(route).status_code == 404
    assert owner.get(route + "?original=1").data == original.data
    assert owner.post(path + "/quote-decision", json={"decision": "declined", "version": result["version"]}).status_code == 409
    assert owner.delete(path + "/share").status_code == 200
    assert guest.post(URL + "/pdf", data={"token": token, "receipt": receipt}).status_code == 404
    assert owner.get(route).status_code == 200
    replacement = owner.post(path + "/duplicate", json={"kind": "invoice"}).json
    assert replacement["source_quote"]["id"] == doc["id"] and "quote_signature" not in replacement
    with app.app_context():
        assert QuoteSignature.query.count() == QuoteReview.query.count() == 1
        Membership.query.filter_by(organization_id=QuoteReview.query.one().organization_id).update(
            {"role": "editor", "permissions": ["invoices"]})
        db.session.commit()
    assert owner.get(route).status_code == 403


def test_stale_links_and_documents_are_rejected(app):
    owner = register(app)
    guest = app.test_client()
    path, quote = issue_quote(owner)
    old = link(owner, path)
    current = link(owner, path)
    assert guest.post(URL, data={"token": old}).status_code == 404
    data = signature(guest, current)
    with app.app_context():
        assert QuoteReview.query.count() == 1
        assert all(old not in row.token_hash and current not in row.token_hash for row in PublicLink.query)
        row = db.session.get(Invoice, quote["id"])
        row.options = {**row.options, "notes": "changed terms"}
        db.session.commit()
    assert guest.post(URL + "/sign", data=data).status_code == 409
    assert guest.post(URL, data={"token": current}).status_code == 409
    with app.app_context():
        assert not QuoteSignature.query.count()
        PublicLink.query.update({"expires_at": utcnow() - timedelta(seconds=1)})
        db.session.commit()
    assert guest.post(URL + "/sign", data=data).status_code == 404
    assert guest.post(URL + "/pdf", data=data).status_code == 404


@pytest.mark.parametrize("scenario", ["expired", "declined", "archive", "billed", "trash", "cancel", "revoke"])
def test_quote_must_still_be_open_when_the_form_arrives(app, scenario):
    owner = register(app)
    guest = app.test_client()
    path, _ = issue_quote(owner, expired=scenario == "expired")
    token = link(owner, path)
    if scenario == "expired":
        preview = guest.post(URL, data={"token": token})
        assert "expired" in preview.text and "data-sign" not in preview.text
        return
    data = signature(guest, token)
    version = owner.get(path).json["version"]
    if scenario == "declined":
        result = owner.post(path + "/quote-decision", json={"version": version, "decision": "declined"})
    elif scenario == "archive":
        result = owner.post(path + "/archive", json={"version": version})
    elif scenario == "billed":
        result = owner.post(path + "/duplicate", json={"kind": "invoice"})
    elif scenario == "trash":
        result = owner.delete(path, json={"version": version})
    elif scenario == "cancel":
        result = owner.post(path + "/cancel", json={"reason": "Replaced"})
    else:
        result = owner.delete(path + "/share")
    assert result.status_code == 200
    expected = 404 if scenario in ("trash", "cancel", "revoke") else 409
    assert guest.post(URL + "/sign", data=data).status_code == expected
    with app.app_context():
        assert not QuoteSignature.query.count()


def test_racing_signatures(app):
    owner = register(app)
    path, _ = issue_quote(owner)
    data = signature(app.test_client(), link(owner, path))

    def attempt(n):
        return app.test_client().post(URL + "/sign", data={**data, "name": f"Signer {n}"}).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(attempt, range(4))) == [200, 409, 409, 409]
    with app.app_context():
        assert QuoteSignature.query.count() == 1
        assert AuditEvent.query.filter_by(action="quote_signed").count() == 1


def test_unique_link_opens_without_tracking_pixels(app, monkeypatch):
    owner = register(app)
    guest = app.test_client()
    path, _ = issue(owner)
    url = urlsplit(owner.post(path + "/share").json["url"]).path
    monkeypatch.setattr("app.quote_review.render_invoice_pdf", lambda doc: b"%PDF-")
    assert guest.head(url).status_code == guest.get(url, headers={"Sec-Purpose": "prefetch"}).status_code == 200
    assert owner.get(path).json["delivery_status"] == "unsent"
    assert guest.get(url).status_code == guest.get(url).status_code == 200
    with app.app_context():
        log = AuditEvent.query.filter_by(action="viewed").one()
        assert log.actor_id is None and log.details == {}
        log.created_at -= timedelta(minutes=2)
        db.session.commit()
    assert guest.get(url).status_code == 200
    history = owner.get(path).json["history"]
    assert sum(event["action"] == "viewed" for event in history) == 2


def test_mobile_signing_and_workspace_activity(workspace, live_url, browser, tmp_path):
    workspace.goto(live_url + "/invoices/9")
    workspace.get_by_role("button", name="Share for signature").click()
    dialog = workspace.get_by_role("dialog")
    dialog.get_by_role("button", name="Create link").click()
    url = dialog.get_by_role("textbox").input_value()
    assert "/shared/quote#" in url
    context = browser.new_context(viewport={"width": 360, "height": 790}, color_scheme="dark")
    try:
        guest = context.new_page()
        guest.goto(live_url + "/shared/quote#" + urlsplit(url).fragment)
        expect(guest.get_by_role("heading", name="Quote QUO-0001")).to_be_visible()
        assert guest.evaluate("document.documentElement.scrollWidth <= innerWidth")
        guest.get_by_label("Full name").fill("Leon Kern")
        address = guest.get_by_label("Customer email")
        address.fill("other@example.test")
        guest.get_by_role("checkbox").check()
        sign = guest.get_by_role("button", name="Sign and accept")
        sign.click()
        expect(guest.locator("[data-problem]")).to_be_visible()
        address.fill("leon@kern.test")
        sign.click()
        expect(guest.get_by_role("heading", name="Quote accepted")).to_be_visible()
        with guest.expect_download() as download:
            guest.get_by_role("button", name="Download signed PDF").click()
        download.value.save_as(tmp_path / "signer.pdf")
        assert (tmp_path / "signer.pdf").read_bytes().startswith(b"%PDF")
        workspace.reload()
        expect(workspace.get_by_label("Customer response")).to_be_disabled()
        expect(workspace.locator(".mg-timeline")).to_contain_text("Signed online")
        expect(workspace.get_by_role("link", name="Signed quote")).to_be_visible()
    finally:
        context.close()
