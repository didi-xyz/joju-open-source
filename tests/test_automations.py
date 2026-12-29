"""Workspace isolation, replay, dates, human review and real browser forms."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import BytesIO
import re
from zipfile import ZipFile

import pytest
from playwright.sync_api import expect
from pypdf import PdfReader

from app.automations import AutomationSettings, InboxSnooze, InvoiceSchedule, _next_date
from app.extensions import db
from app.i18n import business_today
from app.models import AuditEvent, BusinessProfile, Invoice, InvoiceReminder, InvoiceSequence, Membership
from app.payroll import Employee, GeneratedPayslip, Payslip
from test_integrations import application, register, new_key, INVOICES, BODY, headers  # noqa: F401
from test_public_demo import start


def oid(client):
    with client.session_transaction() as state:
        return state["organization_id"]


def act(client, route, **data):
    return client.post(f"/automations/{route}?workspace={oid(client)}", data=data)


def documents(client):
    return client.get("/api/invoices").json


def schedule(client, row):
    return act(client, "schedule", source=row["id"], version=0, action="start", first=business_today().isoformat())


def issue(owner):
    key, _ = new_key(owner, True)
    result = owner.post(INVOICES, headers=headers(key), json={**BODY, "issue": True})
    assert result.status_code == 201, result.json
    return result.json


def test_monthly_schedule_no_duplicate_and_demo_cleanup(application):
    user = start(application)
    source = next(r for r in documents(user) if r["status"] == "overdue")
    assert schedule(user, source).status_code == 303
    assert schedule(user, source).status_code == 409
    assert 'id="due-drafts"' in user.get("/automations").text
    assert application.test_cli_runner().invoke(args=["automations", "run"]).exit_code == 0
    assert len(documents(user)) == 4  # GET and command never run trial schedules
    assert act(user, "prepare").status_code == 303
    assert act(user, "prepare").status_code == 303
    docs = documents(user)
    assert len(docs) == 5
    new = next(r for r in docs if r["number"] == "0005")
    assert new["state"] == "draft" and new["customer"]["name"] == source["customer"]["name"]
    assert new["totals"]["total"] == source["totals"]["total"]
    assert new["issue_date"] == business_today().isoformat()
    with application.app_context():
        version = InvoiceSchedule.query.one().version
        assert AuditEvent.query.filter_by(action="automation_draft").count() == 1
    assert act(user, "schedule", source=source["id"], version=version, action="stop").status_code == 303
    assert act(user, "schedule", source=source["id"], version=version + 1, action="start",
               first=business_today().isoformat()).status_code == 409
    assert act(user, "rules", version=0, action="pause").status_code == 303
    assert user.post("/demo/leave").status_code == 303
    with application.app_context():
        assert not InvoiceSchedule.query.count() and not AutomationSettings.query.count()


def test_owner_scope_workspace_guards_and_stale_settings(application):
    visitor = application.test_client()
    assert visitor.get("/automations").status_code == 302
    assert visitor.post("/automations/prepare").status_code == 302
    one, two = register(application), register(application, "other")
    first = issue(one)
    one_id, two_id = oid(one), oid(two)
    assert one_id != two_id
    assert two.get("/automations").status_code == 200
    assert first["customer"]["name"] not in two.get("/automations").text
    assert schedule(two, first).status_code == 404
    assert one.get(f"/automations?workspace={two_id}").status_code == 409
    assert one.post("/automations/rules", data={"action":"pause","version":"0"}).status_code == 409
    assert act(one, "rules", version=0, action="rules", wait="5", days="7", followup="on").status_code == 303
    assert act(one, "rules", version=0, action="pause").status_code == 409
    assert act(one, "rules", version=1, action="rules", wait="5", days="0").status_code == 422
    assert 'data-reminder=' not in one.get("/automations").text
    with application.app_context():
        Membership.query.filter_by(organization_id=one_id).one().role = "editor"
        db.session.commit()
    assert one.get("/automations").status_code == 403
    for endpoint in ("schedule", "rules", "approve", "prepare", "dismiss"):
        assert act(one, endpoint).status_code == 403


@pytest.mark.parametrize("language", ["en", "de", "fr", "it"])
def test_public_recipes_are_read_only(application, language):
    application.config["PUBLIC_URL"] = "https://billing.example.org"
    visitor = application.test_client()
    result = visitor.get("/automation-recipes?lang=" + language)
    assert result.status_code == 200
    assert f'<html lang="{language}">' in result.text
    assert 'name="workspace"' not in result.text
    assert 'href="/static/api/joju_weekly.json"' in result.text
    assert 'href="/static/api/joju_reconcile.py"' in result.text
    workflow = visitor.get("/static/api/joju_weekly.json")
    assert workflow.status_code == 200 and workflow.json["active"] is False
    assert visitor.get("/static/api/joju_reconcile.py").status_code == 200
    reads = [node for node in workflow.json["nodes"] if node["type"].endswith("httpRequest")]
    assert len(reads) == 2
    for node in reads:
        p = node["parameters"]
        assert "credentials" not in node and p["method"] == "GET"
        assert p["url"].lstrip("=").startswith("https://billing.example.org/api/v1/assistant/records/")
        assert p["genericAuthType"] == "httpHeaderAuth"
        assert p["options"]["pagination"]["pagination"]["completeExpression"] == "={{ $response.body.next === null }}"
    assert not any(token in workflow.text for token in ("webhook", "Bearer ", "joju_test_"))
    assert visitor.post("/automation-recipes").status_code == 405


def test_scheduler_and_pause_all_scoped_to_active_company(application):
    first, second = register(application), register(application, "other")
    for user in (first, second):
        assert schedule(user, issue(user)).status_code == 303
    assert act(first, "rules", action="pause", version=0).status_code == 303
    assert act(first, "prepare").status_code == 409
    assert first.get("/automations").status_code == 200
    application.config.update(PUBLIC_URL="https://billing.example.org", TRUSTED_HOSTS=["billing.example.org"])
    run = application.test_cli_runner().invoke(args=["automations", "run"])
    application.config.update(TRUSTED_HOSTS=None)
    assert run.exit_code == 0, (run.output, run.exception)
    assert len(documents(first)) == 1
    assert len(documents(second)) == 2
    assert act(first, "rules", action="resume", version=1).status_code == 303
    run = application.test_cli_runner().invoke(args=["automations", "run"])
    assert run.exit_code == 0, (run.output, run.exception)
    assert len(documents(first)) == len(documents(second)) == 2


@pytest.mark.parametrize("start_day, expected", [
    (date(2027, 1, 31), date(2027, 2, 28)), (date(2028, 1, 31), date(2028, 2, 29)),
    (date(2028, 2, 29), date(2028, 3, 31)), (date(2028, 12, 31), date(2029, 1, 31)),
])
def test_monthly_anchor(start_day, expected):
    assert _next_date(start_day, 31) == expected


def test_concurrent_preparation_allocates_one_number(application):
    user = register(application)
    assert schedule(user, issue(user)).status_code == 303
    cookie = user.get_cookie("session").value
    def run(_):
        client = application.test_client()
        client.set_cookie("session", cookie)
        return act(client, "prepare").status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, [1, 2])) == [303, 303]
    with application.app_context():
        assert Invoice.query.count() == InvoiceSequence.query.filter_by(kind="invoice").one().value == 2


def test_quotes_and_no_fee_reminder_require_current_data(application):
    user = start(application)
    row = next(r for r in documents(user) if r["status"] == "overdue")
    info = {"kind":"invoice","invoice":row["id"],"version":row["version"],"level":1,
            "body":"Please review this balance.", "due":(business_today() + timedelta(days=4)).isoformat()}
    assert act(user, "approve", **info).status_code == 422
    assert act(user, "approve", checked="on", **info).status_code == 303
    assert act(user, "approve", checked="on", **info).status_code == 409
    assert "data-reminder=" not in user.get("/automations").text
    with application.app_context():
        letter = InvoiceReminder.query.one()
        assert letter.fee == 0 and letter.body == info["body"]
    quote = next(q for q in user.get("/api/invoices?kind=quote").json if q.get("quote_decision") == "accepted")
    action = dict(kind="quote", invoice=quote["id"], version=quote["version"])
    assert act(user, "approve", **action).status_code == 303
    assert act(user, "approve", **action).status_code == 409
    assert len(documents(user)) == 5


def test_payment_changes_invalidate_proposals_and_snoozes(application):
    user = start(application)
    row = next(r for r in documents(user) if r["status"] == "overdue")
    info = {"kind":"invoice","invoice":row["id"],"version":row["version"]}
    assert act(user, "dismiss", **info).status_code == 303
    assert "data-reminder=" not in user.get("/automations").text
    with application.app_context():
        assert InboxSnooze.query.one().until == business_today() + timedelta(days=7)
    payment = user.post(f"/api/invoices/{row['id']}/payments",
                        json={"amount":"1.00", "method":"Cash", "version":row["version"]})
    assert payment.status_code == 200
    assert "data-reminder=" in user.get("/automations").text
    assert act(user, "approve", checked="on", **info).status_code == 409
    assert user.post("/demo/leave").status_code == 303


def test_new_acceptance_is_opt_in_and_reuses_the_quote_link(application):
    user = start(application)
    assert act(user, "rules", version=0, action="rules", wait="5", days="7", auto_quote="on").status_code == 303
    quote = next(q for q in user.get("/api/invoices?kind=quote").json if q.get("quote_decision") == "accepted")
    path = f"/api/invoices/{quote['id']}"
    for decision in ("awaiting", "accepted", "awaiting", "accepted"):
        quote = user.post(path + "/quote-decision", json={"version":quote["version"], "decision":decision}).json
    assert quote["linked_invoice"]["state"] == "draft"
    assert len(documents(user)) == 5


def test_monthly_draft_zip_is_private_and_read_only(application, monkeypatch):
    today = business_today()
    user = start(application, "de")
    company = oid(user)
    other = register(application, "unrelated")
    second = oid(other)
    month = today.isoformat()[:7]
    path = f"/automations/payroll.zip?workspace={company}&month={month}"
    assert 'data-pay-preview' in user.get("/automations").text
    assert other.get(path).status_code == 409
    assert application.test_client().get(path).status_code == 302
    assert user.get("/automations/payroll.zip?month=" + month).status_code == 409
    with application.app_context():
        anna = Employee.query.filter_by(organization_id=company, number="0047").one()
        anna.details = {**anna.details, "ahv_number":"DO-NOT-PRINT"}
        for name, fields in (
            ("Partial", {"start_date":today.replace(day=5).isoformat()}),
            ("Archived", {}), ("Inactive", {"end_date":"2025-12-31"}),
            ("Invalid", {"salary":"0"}), ("Closed", {}), ("Foreign", {}),
        ):
            person = Employee(organization_id=second if name=="Foreign" else company,
                              details={**anna.details, "name":name, **fields}, archived=name=="Archived")
            db.session.add(person)
            db.session.flush()
            if name=="Closed":
                db.session.add(Payslip(organization_id=company, employee_id=person.id,
                    created_by=Membership.query.filter_by(organization_id=company).one().user_id,
                    period_end=_next_date(today,1)-timedelta(days=1),revision=1,snapshot={},cost=1))
        db.session.commit()
        before = Payslip.query.count(), GeneratedPayslip.query.count(), AuditEvent.query.count()
    response = user.get(path)
    assert response.status_code == 200
    assert "no-store" in response.cache_control.to_header()
    assert "attachment" in response.headers["Content-Disposition"]
    with ZipFile(BytesIO(response.data)) as archive:
        filename, = [n for n in archive.namelist() if n.endswith(".pdf")]
        pdf = PdfReader(BytesIO(archive.read(filename)))
        text = pdf.pages[0].extract_text()
        assert "ENTWURF" in text and "Anna Muster" in text and "DO-NOT-PRINT" not in text
        summary = archive.read("Review.txt").decode("utf-8-sig")
        assert "Luca Rossi · Arbeitsstunden erfassen" in summary
        assert "Partial · Teilmonat prüfen" in summary and "Invalid · Lohndaten" in summary
        assert not any(v in summary for v in ("Foreign", "Archived", "Inactive", "Closed", "DO-NOT-PRINT"))
    with application.app_context():
        assert before == (Payslip.query.count(), GeneratedPayslip.query.count(), AuditEvent.query.count())
    assert act(user,"rules",action="pause",version=0).status_code == 303
    assert user.get(path).status_code == 403


def test_payroll_download_uses_current_permissions_and_swiss_company(application):
    client = register(application, "owner")
    company = oid(client)
    path = f"/automations/payroll.zip?workspace={company}&month={business_today().isoformat()[:7]}"
    assert client.get(path).status_code == 404
    with application.app_context():
        profile = BusinessProfile.query.one()
        profile.details = {**profile.details, "country":"DE"}
        db.session.commit()
    assert client.get(path).status_code == 403
    with application.app_context():
        profile = BusinessProfile.query.one()
        profile.details = {**profile.details, "country":"CH"}
        member = Membership.query.one()
        member.role, member.permissions = "editor", ["payroll"]
        db.session.commit()
    assert client.get(path).status_code == 403


def test_review_on_mobile_with_csrf(page, live_url):
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(live_url + "/?lang=de")
    page.get_by_role("button", name="Demo ausprobieren").click()
    page.locator(".top-actions a[href='/automations']").click()
    expect(page.locator("[data-reminder]")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("[data-reminder] button.mg-btn").first.click()
    form = page.locator(".queue-confirm")
    expect(form.locator("textarea")).to_have_value(re.compile("Guten Tag"))
    form.locator("[name=checked]").check()
    form.locator("button").click()
    page.wait_for_url("**/invoices/*")
    page.goto(live_url + "/automations#schedule")
    page.locator('[name="number"]').fill("0001")
    page.locator('[name="first"]').fill(business_today().isoformat())
    page.locator(".queue-fields button").click()
    expect(page.locator('input[value="stop"]')).to_have_count(1)
    page.locator('[href="#inbox"]').click()
    expect(page.locator(".queue-columns a[href*='/edit']").first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator('.queue .mg-tabs [href="#rules"]').click()
    page.get_by_role("button", name="Alle pausieren").click()
    expect(page.get_by_role("button", name="Alle fortsetzen")).to_be_visible()
    assert not failures
