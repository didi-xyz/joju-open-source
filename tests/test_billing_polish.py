"""Billing transitions, month boundaries and API retries with disposable records."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect
from test_automations import act, documents, schedule
from test_backend import app, issue, register  # noqa: F401
from test_company_delivery import connect, plan, sent, smtp  # noqa: F401
from test_public_demo import start
from test_workspace_api import permit

from app import automations
from app.automations import InvoiceSchedule
from app.delivery import FollowUp
from app.extensions import db
from app.i18n import business_today
from app.models import Payment
from app.workspace_api import PREFIX


def test_scheduled_source_can_be_edited_without_drifting(app):
    owner = register(app)
    path, doc = issue(owner)
    year = business_today().year + 1
    first = date(year, 1, 31)
    short_month = date(year, 3, 1) - timedelta(days=1)
    assert act(owner, "schedule", source=doc["id"], action="start", version=0,
               first=first.isoformat(), months=1).status_code == 303
    with app.app_context():
        row = InvoiceSchedule.query.one()
        row.next_date = short_month
        row.last_month = first.replace(day=1)
        db.session.commit()
        version = row.version
    page = owner.get(f'/automations?source={doc["id"]}')
    assert page.status_code == 200 and f'value="{short_month}"' in page.text
    assert 'data-anchor="31"' in page.text
    changes = dict(number=doc["number"], version=version, action="start",
                   first=short_month.isoformat(), auto_issue="on", months=3)
    assert act(owner, "schedule", **changes).status_code == 303
    assert act(owner, "schedule", **changes).status_code == 409
    with app.app_context():
        row = InvoiceSchedule.query.one()
        assert row.auto_issue and row.anchor == 31 and row.months == 3


@pytest.mark.parametrize("filing", ["archive", "delete"])
def test_restoring_an_issued_document_never_restarts_billing(app, smtp, filing):
    owner = register(app)
    path, doc = issue(owner)
    assert connect(owner).status_code == 303
    sent(owner, path, doc)
    plan(owner, path)
    assert schedule(owner, doc).status_code == 303
    for action in (filing, "restore"):
        version = owner.get(path).json["version"]
        result = (owner.delete(path, json={"version": version}) if action == "delete"
                  else owner.post(path + "/" + action, json={"version": version}))
        assert result.status_code == 200
        if action == filing:
            with app.app_context():
                assert not InvoiceSchedule.query.one().enabled
                assert FollowUp.query.one().next_date is None
                # Simulate a document archived before immediate pausing existed.
                InvoiceSchedule.query.one().enabled = True
                FollowUp.query.one().next_date = business_today()
                db.session.commit()
    assert act(owner, "prepare").status_code == 303
    assert len(documents(owner)) == 1
    with app.app_context():
        assert not InvoiceSchedule.query.one().enabled
        assert FollowUp.query.one().next_date is None
    assert not smtp.messages


def test_payment_correction_does_not_restart_collection(app, smtp):
    owner = register(app)
    path, doc = issue(owner)
    assert connect(owner).status_code == 303
    sent(owner, path, doc)
    plan(owner, path)
    paid = owner.post(path + "/payments", json={"amount": "108.10"}).json
    with app.app_context():
        pid = Payment.query.one().id
        assert FollowUp.query.one().next_date is None
        FollowUp.query.one().next_date = business_today()
        db.session.commit()
    result = owner.post(f"{path}/payments/{pid}/correct", json={"version": paid["version"], "reason": "Wrong invoice"})
    assert result.status_code == 200 and result.json["totals"]["balance"] == "108.10"
    with app.app_context():
        assert FollowUp.query.one().next_date is None


def test_manual_reminder_replaces_pending_email_and_refreshes_status(app, smtp):
    owner = register(app)
    path, doc = issue(owner)
    assert connect(owner).status_code == 303
    sent(owner, path, doc)
    reminder = plan(owner, path)
    assert schedule(owner, doc).status_code == 303
    current = owner.get(path).json
    assert current["billing"]["reminder"] == reminder
    assert current["billing"]["schedule"]["enabled"]
    created = owner.post(path + "/reminders", json={"version": current["version"], "level": 1})
    assert created.status_code == 201
    assert act(owner, "rules", action="pause", version=0).status_code == 303
    status = owner.get(path).json["billing"]
    assert status["reminder"] is None and status["schedule"]["enabled"] and status["paused"]
    assert not smtp.messages


def test_invalid_source_rolls_back_only_its_own_draft(app, monkeypatch):
    owner = start(app)
    sources = [d for d in documents(owner) if d["state"] == "issued"][:2]
    assert len(sources) == 2
    for doc in sources:
        assert schedule(owner, doc).status_code == 303
    original = automations.create_draft
    bad = min(d["id"] for d in sources)

    def invalid(kind, **kwargs):
        draft = original(kind, **kwargs)
        if kwargs["client_id"].startswith(f"monthly:{bad}:"):
            raise ValueError("Old item no longer valid")
        return draft

    monkeypatch.setattr(automations, "create_draft", invalid)
    assert act(owner, "prepare").status_code == 303
    assert act(owner, "prepare").status_code == 303
    assert sorted(d["number"] for d in documents(owner)) == [f"{i:04d}" for i in range(1, 6)]
    with app.app_context():
        assert InvoiceSchedule.query.filter_by(enabled=False).one().source_id == bad


def test_parallel_payment_replay_is_atomic_even_with_a_stale_version(app):
    owner = register(app)
    path, doc = issue(owner)
    auth, _ = permit(owner)
    endpoint = PREFIX + path[4:] + "/payments"
    payload = {"amount": "15.50", "version": doc["version"]}

    def pay(_):
        return app.test_client().post(endpoint, headers=auth, json=payload)

    with ThreadPoolExecutor(max_workers=2) as pool:
        for response in pool.map(pay, range(2)):
            assert response.status_code == 200 and response.json["totals"]["paid"] == "15.50"
    client = app.test_client()
    assert client.post(endpoint, headers=auth, json={"amount": "50"}).status_code == 409
    assert client.post(endpoint, headers={**auth, "Idempotency-Key": ""}, json=payload).status_code == 422
    with app.app_context():
        assert Payment.query.count() == 1


def test_schedule_preview_and_edit_on_phone(page, live_url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 320, "height": 800})
    page.goto(live_url + "/?lang=en")
    page.get_by_role("button", name="Try the demo").first.click()
    page.wait_for_selector(".demo-strip")
    page.goto(live_url + "/automations#schedule")
    year = business_today().year + 1
    page.locator('[name="number"]').fill("0001")
    expect(page.locator('[data-customer]')).to_contain_text("CHF")
    page.locator('[name="first"]').fill(f"{year}-01-31")
    expect(page.locator('[data-dates]')).to_contain_text(f".02.{year}")
    page.locator(".queue-submit button").click()
    page.locator('.queue-entry a.mg-btn[href*="source="]').click()
    expect(page.locator('[name="number"]')).to_have_attribute("readonly", "")
    page.locator('select[name="months"]').select_option("3")
    expect(page.locator('[data-dates]')).to_contain_text(f"30.04.{year}")
    page.locator(".queue-submit button").click()
    expect(page.locator(".queue-entry").filter(has_text="Quarterly")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors
