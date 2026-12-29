"""Roles and company boundaries for project work, billing and reports."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest

from app import create_app
from app.extensions import db
from app.i18n import business_today
from app.models import utcnow, utc_timestamp, BusinessProfile, Invoice, Membership, User
from app.projects import TimeEntry
from app.services import new_business

PROJECTS = "/api/projects"
TIME = PROJECTS + "/time"
TIMER = PROJECTS + "/timer"
EXPORT = "/projects/export.xlsx"


@pytest.fixture
def app():
    application = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False,
        "WTF_CSRF_ENABLED": False, "SECRET_KEY": "projects-test", "DEMO_MODE": False,
        "SESSION_COOKIE_SECURE": False,
    })
    with application.app_context():
        db.create_all()
        _, oid = new_business("Owner", "Studio", "owner@example.test", "project-test")
        new_business("Other", "Company B", "other@example.test", "project-test")
        for name, role, grant in (
            ("Staff", "editor", ["projects"]), ("Legacy", "editor", None),
            ("Viewer", "viewer", None), ("NoAccess", "editor", ["receipts"]),
        ):
            person = User(email_verified_at=utcnow(), name=name, email=name.lower()+"@example.test", password_hash="unused")
            db.session.add(person)
            db.session.flush()
            db.session.add(Membership(user_id=person.id, organization_id=oid,
                                      role=role, permissions=grant))
        db.session.commit()
    yield application
    with application.app_context():
        db.engine.dispose()


def login(app, name):
    client = app.test_client()
    with app.app_context(), client.session_transaction() as session:
        user = User.query.filter_by(name=name).one()
        session["_user_id"] = str(user.id)
        session["login_instance"] = utc_timestamp(user.created_at).isoformat()
        session["organization_id"] = Membership.query.filter_by(user_id=user.id).one().organization_id
    return client


def project(client, **extra):
    body = dict(name="Identity", customer="Private customer", budget_minutes=250)
    response = client.post(PROJECTS, json={**body, **extra})
    assert response.status_code == 201, response.data
    return response.json


def entry(client, p, **extra):
    body = dict(project_id=p["id"], day="2025-03-10", seconds=5400, description="Review work")
    response = client.post(TIME, json={**body, **extra})
    assert response.status_code == 201, response.data
    return response.json


def test_access_and_data_minimisation(app):
    owner, staff, other = (login(app, n) for n in ("Owner", "Staff", "Other"))
    p = project(owner)
    hidden = project(owner, name="Secret project", status="paused")
    foreign = project(other, name="Another project")
    row = entry(owner, p, description="Secret description")
    mine = entry(staff, p)
    assert staff.get(PROJECTS).json == [{"id": p["id"], "name": "Identity", "status": "active"}]
    result = staff.get(TIME)
    assert result.json["count"] == 1 and result.json["seconds"] == 5400
    assert result.json["entries"] == [mine]
    for private in (b"employee", b"budget", b"customer", b"invoice_id", b"Secret", b"Owner", b"Another"):
        assert private not in result.data
    page = staff.get("/projects")
    assert page.status_code == 200
    for module in (b"/invoices", b"/receipts", b"/customers", b"/settings", b"projectDialog", b"billing"):
        assert module not in page.data
    for url in ("/invoices", "/api/profile", "/api/receipts", "/customers", EXPORT):
        assert staff.get(url).status_code == 403
    assert staff.get(TIME + "?user_id=1").status_code == 403
    assert staff.post(TIME, json={"user_id": 1}).status_code == 422
    assert staff.post(PROJECTS, json={"name": "other"}).status_code == 403
    assert staff.patch(f"{PROJECTS}/{p['id']}", json={}).status_code == 403
    assert staff.post(f"{PROJECTS}/{p['id']}/invoice", json={}).status_code == 403
    for client in (staff, other):
        for method in (client.patch, client.delete):
            assert method(f"{TIME}/{row['id']}", json={"version": 1}).status_code == 404
    for invalid in (hidden, foreign):
        assert staff.post(TIMER+"/start", json={"project_id": invalid["id"]}).status_code == 404
        assert staff.patch(f"{TIME}/{mine['id']}", json={
            "version": mine["version"], "project_id":invalid["id"],
        }).status_code == 404
    assert other.get(TIME).json["count"] == 0
    assert other.patch(f"{PROJECTS}/{p['id']}", json={"version":1}).status_code == 404
    assert other.get(EXPORT + "?workspace=1").status_code == 409
    denied = login(app, "NoAccess")
    for url in ("/projects", PROJECTS, TIME, EXPORT):
        assert denied.get(url).status_code == 403
    assert app.test_client().get(TIME).status_code == 401


def test_bookkeeper_and_full_editor(app):
    manager, viewer = login(app, "Legacy"), login(app, "Viewer")
    p = project(manager)
    row = entry(manager, p)
    assert viewer.get("/projects").status_code == 200
    result = viewer.get(TIME).json
    assert result["entries"][0]["employee"] == "Legacy" and not result["entries"][0]["editable"]
    assert viewer.get(EXPORT).status_code == 200
    for path in (PROJECTS, TIME, TIMER+"/start", f"{PROJECTS}/{p['id']}/invoice"):
        assert viewer.post(path, json={}).status_code == 403
    assert viewer.patch(f"{TIME}/{row['id']}", json={"version":1}).status_code == 403
    assert viewer.delete(f"{TIME}/{row['id']}", json={"version":1}).status_code == 403
    assert manager.patch(f"{PROJECTS}/{p['id']}", json={"version":1, "status":"completed"}).status_code == 200
    assert manager.patch(f"{PROJECTS}/{p['id']}", json={"version":1, "status":"active"}).status_code == 409


def test_timer_is_personal_persistent_and_unique(app, monkeypatch):
    owner, staff = login(app, "Owner"), login(app, "Staff")
    p = project(owner)
    now = datetime(2025, 10, 15, 22, 30, tzinfo=timezone.utc)
    monkeypatch.setattr("app.projects.utcnow", lambda: now)
    payload = {"project_id":p["id"], "billable":False, "description":"Planning"}
    first = staff.post(TIMER+"/start", json=payload)
    assert first.status_code == 201 and first.json["day"] == "2025-10-16"
    assert staff.post(TIMER+"/start", json=payload).status_code == 409
    assert owner.get(TIME).json["timer"] is None
    assert owner.post(TIMER+"/start", json=payload).status_code == 201
    url = f"{TIMER}/{first.json['id']}/stop"
    assert owner.post(url).status_code == 404
    now += timedelta(seconds=3719)
    data = login(app, "Staff").get(TIME).json
    assert data["timer"]["elapsed"] == 3719 and data["count"] == 0
    owner.patch(f"{PROJECTS}/{p['id']}", json={"version":1, "status":"paused"})
    assert staff.post(url).json["seconds"] == 3719
    assert staff.post(url).status_code == 409
    result = staff.get(TIME).json
    assert result["projects"] == [] and result["seconds"] == 3719 and not result["billable"]
    assert not result["entries"][0]["editable"]
    assert staff.delete(f"{TIME}/{first.json['id']}", json={"version":2}).status_code == 404
    assert staff.post(TIMER+"/start", json=payload).status_code == 404


def test_entry_validation_edits_and_deletion(app):
    owner, staff = login(app, "Owner"), login(app, "Staff")
    p = project(owner)
    assert owner.post(PROJECTS, json={"name":"Test","budget_minutes":-10}).status_code == 422
    data = dict(project_id=p["id"], day="2025-03-10", seconds=30)
    for invalid in ({"seconds":0}, {"seconds":86401}, {"billable":1}, {"seconds":3.75},
                    {"day":(business_today()+timedelta(days=1)).isoformat()}, {"description":"a"*1001}):
        assert staff.post(TIME, json={**data, **invalid}).status_code == 422
    row = entry(staff, p)
    url = f"{TIME}/{row['id']}"
    edited = staff.patch(url, json={"version":1, "seconds":900, "billable":False}).json
    assert edited["version"] == 2 and edited["seconds"] == 900 and not edited["billable"]
    assert staff.delete(url, json={"version":1}).status_code == 409
    assert staff.delete(url, json={"version":2}).status_code == 204
    assert not owner.get(TIME).json["count"]


def test_export_filters_and_billing_lock(app):
    owner, staff = login(app, "Owner"), login(app, "Staff")
    p = project(owner)
    mine = entry(staff, p, description="=internal")
    entry(staff, p, seconds=900, billable=False, description="Break")
    entry(staff, p, day="2025-03-11", description="Another day")
    entry(staff, project(owner, name="Elsewhere"), description="Other project")
    entry(owner, p, description="Separate employee")
    staff_id = next(r["id"] for r in owner.get(TIME).json["employees"] if r["name"]=="Staff")
    filters = dict(start="2025-03-10",end="2025-03-10",user_id=staff_id)
    params = {**filters,"project_id":p["id"]}
    summary = owner.get(TIME, query_string=params).json
    assert summary["seconds"] == 6300 and summary["billable"] == summary["available"] == 5400
    assert owner.get(TIME, query_string={**params,"end":"2025-03-09"}).status_code == 422
    with ZipFile(BytesIO(owner.get(EXPORT, query_string=params).data)) as contents:
        strings = contents.read("xl/sharedStrings.xml")
        assert b"=internal" in strings and b"Break" in strings
        assert all(x not in strings for x in (b"Another day", b"Other project", b"Separate employee"))
        assert b"<f>" not in contents.read("xl/worksheets/sheet1.xml")
    path = f"{PROJECTS}/{p['id']}/invoice"
    data = dict(**filters, version=p["version"], rate="100", tax="8.1", fingerprint=summary["fingerprint"])
    entry_path = f"{TIME}/{mine['id']}"
    assert staff.patch(entry_path, json={"version":1, "description":"Private note"}).status_code == 200
    assert owner.post(path, json=data).status_code == 409
    data["fingerprint"] = owner.get(TIME, query_string=params).json["fingerprint"]
    response = owner.post(path, json=data)
    assert response.status_code == 201
    assert owner.post(path, json=data).status_code == 409
    assert staff.patch(entry_path, json={"version":2, "seconds":60}).status_code == 409
    assert owner.delete(entry_path, json={"version":2}).status_code == 409
    assert owner.get(TIME, query_string=params).json["available"] == 0
    with app.app_context():
        invoice = Invoice.query.one()
        assert invoice.state == "draft" and invoice.total == Decimal("162.15")
        assert invoice.items[0].quantity == Decimal("1.5") and not invoice.items[0].description
        assert invoice.customer["name"] == "Private customer"
        assert TimeEntry.query.filter_by(invoice_id=invoice.id).one().id == mine["id"]
        assert not invoice.attachments


def test_daily_report_groups_staff_without_disclosing_notes(app):
    from pypdf import PdfReader
    owner, staff = login(app, "Owner"), login(app, "Staff")
    p = project(owner, name="Installation")
    entry(staff, p, seconds=3600, description="Private conversation")
    entry(owner, p, seconds=1800)
    entry(staff, p, day="2025-03-12", seconds=2700)
    entry(staff, p, day="2025-03-14", seconds=900, billable=False)
    summary = owner.get(TIME, query_string={"project_id":p["id"]}).json
    draft = owner.post(f"{PROJECTS}/{p['id']}/invoice", json={
        "rate":"100", "tax":"8.1", "version":p["version"], "timesheet":True,
        "fingerprint":summary["fingerprint"],
    })
    assert draft.status_code == 201
    result = owner.get(f"/invoices/{draft.json['id']}/pdf")
    assert result.status_code == 200
    pages = PdfReader(BytesIO(result.data)).pages
    assert len(pages) == 2
    report = pages[1].extract_text()
    for required in ("Installation", "10.03.2025", "12.03.2025", "01:30:00", "00:45:00", "02:15:00"):
        assert required in report
    for private in ("14.03.2025", "Private conversation", "Review work", "Staff", "Owner"):
        assert private not in report
    assert "Employee" not in report


def test_admin_assigns_current_team_members_only(app):
    owner, staff, legacy, viewer = (login(app, n) for n in ("Owner", "Staff", "Legacy", "Viewer"))
    p = project(owner)
    with app.app_context():
        ids = {u.name: u.id for u in User.query.all()}
    choices = owner.get(TIME).json
    assert choices["employees"] == []
    assert choices["my_id"] == ids["Owner"]
    assert {p["name"] for p in choices["assignees"]} == {"Owner", "Staff", "Legacy"}
    assert b'entryEmployee' in owner.get("/projects").data
    body = dict(project_id=p["id"], day="2025-03-10", seconds=1000)
    for client in (staff, legacy, viewer):
        assert "assignees" not in client.get(TIME).json
        assert b'entryEmployee' not in client.get("/projects").data
        assert client.post(TIME, json={**body, "user_id":ids["Owner"]}).status_code in (403, 422)
    for forbidden in ("Viewer", "NoAccess", "Other"):
        assert owner.post(TIME, json={**body, "user_id":ids[forbidden]}).status_code == 409
    row = entry(owner, p, user_id=ids["Staff"])
    assert row["employee"] == "Staff" and row["reassignable"]
    assert staff.get(TIME).json["count"] == 1
    url = f"{TIME}/{row['id']}"
    assert staff.patch(url, json={"version":1, "user_id":ids["Owner"]}).status_code == 422
    assert legacy.patch(url, json={"version":1, "seconds":60}).status_code == 404
    assert owner.patch(url, json={"version":1, "user_id":ids["Other"]}).status_code == 409
    reassigned = owner.patch(url, json={"version":1, "user_id":ids["Legacy"]})
    assert reassigned.json["employee"] == "Legacy"
    assert staff.get(TIME).json["count"] == 0
    with app.app_context():
        Membership.query.filter_by(user_id=ids["Legacy"]).delete()
        Membership.query.filter_by(user_id=ids["Staff"]).one().permissions = ["receipts"]
        db.session.commit()
    choices = owner.get(TIME).json
    assert choices["employees"] == [{"id":ids["Legacy"], "name":"Legacy"}]
    assert choices["assignees"] == [{"id":ids["Owner"], "name":"Owner"}]
    for revoked in ("Staff", "Legacy"):
        assert owner.post(TIME, json={**body, "user_id":ids[revoked]}).status_code == 409
    assert owner.patch(url, json={"version":2, "seconds":600}).json["employee"] == "Legacy"
    assert owner.patch(url, json={"version":3, "user_id":ids["Owner"]}).json["employee"] == "Owner"


def test_admin_cannot_transfer_personal_timer(app):
    owner, staff = login(app, "Owner"), login(app, "Staff")
    p = project(owner)
    admin_id = owner.get(TIME).json["my_id"]
    payload = {"project_id":p["id"]}
    assert owner.post(TIMER+"/start", json={**payload, "user_id":admin_id}).status_code == 422
    timer = staff.post(TIMER+"/start", json=payload).json
    stopped = staff.post(f"{TIMER}/{timer['id']}/stop").json
    assert not owner.get(TIME).json["entries"][0]["reassignable"]
    path = f"{TIME}/{timer['id']}"
    assert owner.patch(path, json={"user_id":admin_id, "version":stopped["version"]}).status_code == 409
    assert owner.patch(path, json={"seconds":60, "version":stopped["version"]}).json["employee"] == "Staff"


@pytest.mark.parametrize(("lang", "label"), [
    ("en", "Employee"), ("de", "Mitarbeiter"), ("fr", "Collaborateur"), ("it", "Collaboratore"),
])
def test_optional_employee_pdf_groups_only_selected_hours(app, lang, label):
    from pypdf import PdfReader

    owner, staff = login(app, "Owner"), login(app, "Staff")
    with app.app_context():
        company = BusinessProfile.query.filter_by(organization_id=1).one()
        company.details = {**company.details, "language":lang}
        db.session.commit()
    assert label in owner.get("/projects").get_data(as_text=True)
    p = project(owner, name="Installation")
    entry(staff, p, seconds=3600, description="Private conversation")
    entry(staff, p, seconds=600, description="Confidential")
    entry(owner, p, seconds=1800)
    entry(staff, p, seconds=900, day="2025-03-11")
    entry(staff, p, seconds=1200, billable=False)
    entry(staff, p, seconds=4500, day="2025-03-12")
    filters = dict(project_id=p["id"], end="2025-03-11")
    summary = owner.get(TIME, query_string=filters).json
    data = dict(rate="100", tax="8.1", version=p["version"], timesheet=True,
                fingerprint=summary["fingerprint"], end=filters["end"])
    path = f"{PROJECTS}/{p['id']}/invoice"
    for invalid in ({"include_employees":"true"}, {"include_employees":1},
                    {"include_employees":True, "timesheet":False}):
        assert owner.post(path, json={**data, **invalid}).status_code == 400
    draft = owner.post(path, json={**data, "include_employees":True})
    assert draft.status_code == 201
    pdf = owner.get(f"/invoices/{draft.json['id']}/pdf")
    pages = PdfReader(BytesIO(pdf.data)).pages
    assert len(pages) == 2
    assert "Staff" not in pages[0].extract_text()
    report = pages[1].extract_text()
    assert label in report and report.count("Staff") == 2 and report.count("Owner") == 1
    for value in ("10.03.2025", "11.03.2025", "01:10:00", "00:30:00", "00:15:00", "01:55:00"):
        assert value in report
    for private in ("12.03.2025", "Private conversation", "Confidential", "Review work",
                    "00:20:00", "01:15:00", "@example.test"):
        assert private not in report
