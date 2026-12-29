"""A synthetic mailbox and isolated companies only. Never read or send real mail."""
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
import sqlite3

import pytest

from app.extensions import db
from app.automations import AutomationSettings
from app.models import AuditEvent, Organization, Receipt
from app.static.api import receipt_inbox as runner
from test_receipts import account, app, image_bytes, owner, receipt_pdf, recognition, upload  # noqa: F401


KEYS = "/api/settings/keys"
INTAKE = "/api/v1/receipts"


def credential(client, scope="receipt_upload"):
    response = client.post(KEYS, json={"name": "Receipt tests", "scope": scope})
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json["secret"]}


def submit(client, auth, content, name="purchase.pdf"):
    return client.post(INTAKE, headers=auth, data={"file": (BytesIO(content), name)})


def test_receipt_intake_scoped_review_and_deduplication(app, owner, recognition, receipt_pdf):
    auth = credential(owner)
    app.config["OPENAI_API_KEY"] = "mock"
    owner.put("/api/receipts/preferences", json={"ai": True})
    other = account(app, "other")
    other_auth = credential(other)
    response = submit(other, auth, receipt_pdf)
    assert response.status_code == 201
    assert response.json == {"duplicate": False, "review_required": True}
    assert "no-store" in response.cache_control
    assert other.get("/api/receipts").json["total"] == 0
    data, = owner.get("/api/receipts").json["rows"]
    assert data["day"] == "2024-04-12" and data["period"] == "2024-04"
    assert data["merchant"] == "Alpine Office Supplies" and not data["has_expense"]
    recognition.sdk.assert_not_called()
    again = submit(other, auth, receipt_pdf, "renamed.png")
    assert again.status_code == 200 and again.json == {"duplicate": True}
    assert upload(owner, receipt_pdf).json["duplicate"]
    assert submit(owner, other_auth, receipt_pdf).status_code == 201
    with app.app_context():
        assert Receipt.query.count() == 2
        events = AuditEvent.query.filter_by(action="receipt_uploaded").all()
        assert len(events) == 2 and len({event.organization_id for event in events}) == 2
        for event in events:
            assert event.actor_id is None
            assert set(event.details) == {"receipt", "api_key_id"}


def test_receipt_upload_key_is_write_only_and_pauses_with_workspace(app, owner):
    raw = image_bytes()
    assert submit(owner, {}, raw).status_code == 401
    wrong = credential(owner, "invoices")
    assert submit(owner, wrong, raw).status_code == 403
    auth = credential(owner)
    api = app.test_client()
    assert api.get(INTAKE, headers=auth).status_code == 405
    assert api.get("/api/receipts", headers=auth).status_code == 401
    assert api.post("/api/v1/expenses", headers=auth, json={}).status_code == 403
    assert api.post("/api/v1/invoices", headers=auth, json={}).status_code == 403
    assert submit(api, auth, raw).status_code == 201
    listing = owner.get("/api/receipts").json
    assert listing["counts"]["unfiled"] == 1
    with app.app_context():
        db.session.add(AutomationSettings(organization_id=Organization.query.one().id, paused=True))
        db.session.commit()
    assert submit(api, auth, raw).status_code == 403


def test_rotating_credentials_during_recognition_aborts_write(app, owner, monkeypatch):
    auth = credential(owner)
    current = owner.get(KEYS).json[0]
    import app.receipts as service

    original = service.extract

    def rotate(raw, ai):
        assert not ai
        with app.app_context():
            response = owner.post(f"{KEYS}/{current['id']}/rotate", json={"prefix": current["prefix"]})
            assert response.status_code == 200
        return original(raw, ai)

    monkeypatch.setattr(service, "extract", rotate)
    assert submit(app.test_client(), auth, image_bytes()).status_code == 401
    assert not owner.get("/api/receipts").json["total"]


def test_intake_rejects_bad_data_before_saving(owner):
    auth = credential(owner)
    data = image_bytes()
    assert submit(owner, auth, b"unrecognized").status_code == 422
    assert submit(owner, auth, b"x" * (12 * 1024**2 + 1)).status_code == 422
    assert owner.post(INTAKE, json={"file": "path"}, headers=auth).status_code == 422
    for extra in [{"file": [(BytesIO(data), "a"), (BytesIO(data), "b")]}, {"workspace": "2"},
                  {"file": (BytesIO(data), "a"), "organization_id": "2"}]:
        assert owner.post(INTAKE, headers=auth, data=extra).status_code == 422
    assert not owner.get("/api/receipts").json["total"]


@pytest.mark.parametrize("lang", ["en", "de", "fr", "it"])
def test_inbox_setup_guide(app, lang):
    client = app.test_client()
    page = client.get("/receipt-inbox?lang=" + lang)
    assert page.status_code == 200 and f'<html lang="{lang}">'.encode() in page.data
    assert b"JOJU_IMAP_TOKEN" in page.data and b"/static/api/receipt_inbox.py" in page.data
    assert b"def process(" in client.get("/static/api/receipt_inbox.py").data


def test_receipt_import_guide_layout_and_download(live_url, page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    for lang, width in (("de", 320), ("fr", 390), ("it", 825), ("en", 1280)):
        page.set_viewport_size({"width": width, "height": 820})
        page.goto(live_url + "/receipt-inbox?lang=" + lang)
        page.locator("[data-theme-switch]").click()
        page.evaluate("document.fonts.ready")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("html").get_attribute("lang") == lang
    with page.expect_download() as downloading:
        page.locator("[download='receipt_inbox.py']").click()
    assert downloading.value.path().read_text(encoding="utf-8") == Path(runner.__file__).read_text(encoding="utf-8")
    assert not errors


def mail(*files):
    msg = EmailMessage()
    msg["From"] = "private@example.test"
    msg["Subject"] = "Private subject"
    msg.set_content("Private body")
    msg.add_attachment(b"logo", maintype="image", subtype="png", filename="signature.png", disposition="inline")
    for index, file in enumerate(files):
        msg.add_attachment(file, maintype="application", subtype="pdf", filename=f"private{index}.pdf")
    return msg.as_bytes()


class Mailbox:
    validity = 35

    def __init__(self):
        self.inbox = [mail(b"pre-existing")]

    def select(self, name, *, readonly):
        assert name == "INBOX" and readonly
        return "OK", [str(len(self.inbox)).encode()]

    def response(self, attribute):
        value = self.validity if attribute == "UIDVALIDITY" else len(self.inbox) + 1
        return attribute, [str(value).encode()]

    def uid(self, operation, uid, *criteria):
        if operation == "SEARCH":
            return "OK", [b" ".join(str(i).encode() for i in range(1, len(self.inbox) + 1))]
        assert operation == "FETCH"
        item = self.inbox[int(uid) - 1]
        if criteria == ("(RFC822.SIZE)",):
            return "OK", [f"{uid} (RFC822.SIZE {len(item)})".encode()]
        assert "BODY.PEEK[]" in criteria[0]
        return "OK", [(b"header", item), b")"]


def test_mail_import_full_path_privacy_and_replay(app, owner, monkeypatch, receipt_pdf):
    key = credential(owner)["Authorization"].split()[1]
    client = app.test_client()
    requests = []

    class Connection:
        def __init__(self, host, **kwargs):
            assert host == "joju.invalid"

        def request(self, method, path, payload, headers):
            assert method == "POST" and path == INTAKE
            assert b"private" not in payload.lower()
            requests.append(payload)
            self.response = client.post(path, headers=headers, data=payload)

        def getresponse(self):
            self.status = self.response.status_code
            return self

        def read(self, n):
            return self.response.data[:n]

        def close(self):
            pass

    monkeypatch.setattr(runner, "HTTPSConnection", Connection)
    box, state = Mailbox(), sqlite3.connect(":memory:")
    runner.process(box, "acct", state, "start", "")
    box.inbox.extend([mail(receipt_pdf), mail(receipt_pdf)])
    assert runner.process(box, "acct", state, "check", "") == 0 and not requests
    assert runner.process(box, "acct", state, "run", key) == 0 and len(requests) == 2
    assert runner.process(box, "acct", state, "run", key) == 0 and len(requests) == 2
    row, = owner.get("/api/receipts").json["rows"]
    assert row["filename"] == "receipt.pdf" and row["day"] == "2024-04-12"
    box.inbox.extend([mail(b"broken"), mail()])
    assert runner.process(box, "acct", state, "run", key) == 2
    assert len(requests) == 3
    state.close()


def test_incomplete_email_replays_without_advancing(monkeypatch):
    box, state = Mailbox(), sqlite3.connect(":memory:")
    runner.process(box, "acct", state, "start", "")
    box.inbox.extend([mail(b"ok"), mail(b"first", b"second")])
    received = []

    def transmit(key, extension, content):
        received.append(content)
        if len(received) == 3:
            raise runner.InboxError("Paused")
        return "imported"

    monkeypatch.setattr(runner, "upload", transmit)
    with pytest.raises(runner.InboxError):
        runner.process(box, "acct", state, "run", "key")
    runner.process(box, "acct", state, "run", "key")
    assert received == [b"ok", b"first", b"second", b"first", b"second"]
    box.validity += 1
    with pytest.raises(runner.InboxError):
        runner.process(box, "acct", state, "run", "key")
    state.close()
