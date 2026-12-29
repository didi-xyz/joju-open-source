"""Destructive workflows only ever touch temporary isolated test databases."""

from datetime import timedelta
from io import BytesIO
import re
from zipfile import ZipFile

import pytest
from flask import session
from flask_login import login_user
from playwright.sync_api import expect
from sqlalchemy.exc import IntegrityError

from app import account, demo, verification
from app.extensions import db
from app.integrations import ApiKey
from app.invitations import BookkeeperInvitation
from app.models import (
    EmailChallenge, Invoice, Membership, OIDCIdentity, Organization, Receipt, User, utcnow,
)
from test_backend import app, issue, register  # noqa: F401
from test_invoice_start import SIGNUP
from test_portability import ids


def scope(client):
    response = client.get("/account")
    assert response.status_code == 200, response.data[:200]
    assert response.cache_control.no_store
    return re.search(r'name="scope" value="([^"]+)"', response.text)[1]


def delete(client, **changes):
    data = {"confirm": "delete", "password": "testing-pass", "scope": changes.get("scope") or scope(client)}
    return client.post("/account/close", data={**data, **changes})


def invite(app, owner, guest, role="owner"):
    founder, company = ids(owner)
    uid, _ = ids(guest)
    with app.app_context():
        user = db.session.get(User, uid)
        db.session.add_all([
            Membership(user_id=uid, organization_id=company, role=role),
            BookkeeperInvitation(organization_id=company, email=user.email, role=role,
                token_hash="a"*64, created_by=founder, accepted_by=uid, accepted_at=utcnow(),
                expires_at=utcnow() + timedelta(days=3)),
        ])
        db.session.commit()


def test_delete_all_tenant_rows_and_revoke_other_sessions(app):
    owner = register(app)
    uid, org = ids(owner)
    with app.test_request_context("/"):
        login_user(db.session.get(User, uid))
        session["organization_id"] = org
        demo._sample_data(org, uid, "de")
        db.session.add(OIDCIdentity(user_id=uid, provider="google", issuer="test", subject="test"))
        db.session.commit()
    other = app.test_client()
    assert other.post("/login", data={"email": "owner@work.test", "password": "testing-pass"}).status_code == 302
    legacy = app.test_client()
    with other.session_transaction() as existing, legacy.session_transaction() as old:
        old.update(existing)
        old.pop("login_instance")
    assert delete(owner).status_code == 303
    with app.app_context():
        for table in db.metadata.sorted_tables:
            if "organization_id" in table.c:
                assert not db.session.scalar(db.select(db.func.count()).select_from(table)), table.name
        assert not User.query.count() and not Organization.query.count() and not OIDCIdentity.query.count()
    register(app)
    assert other.get("/account").status_code == 302
    assert legacy.get("/account").status_code == 302
    assert owner.get("/api/invoices").status_code == 401


def test_invited_administrator_cannot_erase_host_company(app):
    owner = register(app)
    guest = register(app, "guest@team.test")
    guest_id, own = ids(guest)
    _, host = ids(owner)
    issue(owner)
    invite(app, owner, guest)
    assert guest.post(f"/workspaces/{host}/switch").status_code == 302
    with app.app_context():
        db.session.add_all([
            Receipt(organization_id=host, uploaded_by=guest_id, filename="work.jpg", mime="image/jpeg",
                    content=b"private", digest="b"*64, pages=1, source="manual"),
            ApiKey(organization_id=host, created_by=guest_id, name="Former team", prefix="123",
                   token_hash="c"*64),
        ])
        db.session.commit()
    assert delete(guest, company_id=host, user_id=ids(owner)[0]).status_code == 303
    with app.app_context():
        assert db.session.get(User, guest_id) is None
        assert not db.session.get(Organization, own)
        assert db.session.get(Organization, host)
        assert Invoice.query.one().organization_id == host
        assert ApiKey.query.one().revoked_at
        assert not BookkeeperInvitation.query.count()
        author = db.session.get(User, Receipt.query.one().uploaded_by)
        assert author.disabled_at and not author.password_hash and author.email != "guest@team.test"
    assert len(owner.get("/api/invoices").json) == 1


def test_cannot_confirm_stale_or_other_session_scope(app):
    user, other = register(app), register(app, "other@work.test")
    key = scope(user)
    assert delete(other, scope=key).status_code == 409
    assert delete(user, scope=key+"stale").status_code == 409
    assert delete(user, password="bad").status_code == 403
    assert delete(user, confirm="").status_code == 422
    invite(app, other, user)
    assert delete(user, scope=key).status_code == 409
    with app.app_context():
        assert Organization.query.count() == User.query.count() == 2


def test_atomic_failure_rolls_back_files_and_grants(app, monkeypatch):
    user = register(app)
    issue(user)

    def fail(user):
        raise IntegrityError("failed", (), None)

    monkeypatch.setattr(account, "_detach", fail)
    assert delete(user).status_code == 409
    assert len(user.get("/api/invoices").json) == 1
    with app.app_context():
        assert Organization.query.count() == Membership.query.count() == User.query.count() == 1


def test_passwordless_requires_dedicated_one_time_code(app, monkeypatch):
    user = register(app)
    with app.app_context():
        User.query.one().password_hash = ""
        db.session.commit()
    assert delete(user, code="12345678").status_code == 403
    monkeypatch.setattr(verification, "_new_code", lambda: "12345678")
    monkeypatch.setattr(verification, "_send_message", lambda *args: True)
    assert user.post("/account/code").status_code == 200
    assert delete(user, code="00000000").status_code == 403
    with app.app_context():
        assert EmailChallenge.query.one().attempts == verification.ATTEMPTS - 1
    assert delete(user, code="12345678").status_code == 303
    with app.app_context():
        assert not EmailChallenge.query.count() and not User.query.count()


def test_anonymous_demo_and_bearer_blocked(app):
    guest = app.test_client()
    for path in ("export", "close", "code"):
        assert guest.post("/account/" + path).status_code == 302
    guest.post("/demo?lang=en")
    assert guest.get("/account").status_code == 403
    assert guest.post("/account/export").status_code == 403
    user = register(app)
    assert user.post("/account/export", headers={"Authorization": "Bearer pretend"}).status_code == 403
    app.config["WTF_CSRF_ENABLED"] = True
    for path in ("export", "close", "code"):
        assert user.post("/account/" + path).status_code == 400


def test_former_staff_can_delete_login_after_last_workspace_is_gone(app):
    user = register(app)
    with app.app_context():
        Membership.query.delete()
        db.session.commit()
    login = app.test_client()
    assert login.post("/login", data={"email": "owner@work.test", "password": "testing-pass"}).location == "/account"
    assert login.get("/api/invoices").status_code == 401
    page = login.get("/account")
    assert page.status_code == 200 and 'rel="canonical"' not in page.text
    with login.post("/account/export") as response:
        names = ZipFile(BytesIO(response.data)).namelist()
        assert "Account/profile.json" in names and len(names) == 3
    assert delete(login).status_code == 303


def test_demo_can_remove_only_its_own_payslip_copy(app):
    demo_client = app.test_client()
    demo_client.post("/demo?lang=en")
    employee = demo_client.get("/api/payroll").json["employees"][0]
    history = f'/api/payroll/employees/{employee["id"]}/history'
    slip = demo_client.post("/api/payroll/generate", json={
        "employee_id": employee["id"], "start": "2026-12-01", "end": "2026-12-31",
        "note": "Payment on 23 December",
        "additions": [{"kind": "expense", "label": "Train", "amount": "24.30"}],
    })
    assert slip.status_code == 200
    item = next(r for r in demo_client.get(history).json if r["generated"])
    assert item["can_delete"]
    body = {"slips": [{field: item[field] for field in ("id", "generated", "created_at")}]}
    outsider = app.test_client()
    outsider.post("/demo?lang=en")
    assert outsider.delete(history, json=body).status_code == 404
    assert demo_client.delete(history, json=body).status_code == 204
    assert all(not r["generated"] for r in demo_client.get(history).json)


@pytest.mark.parametrize("width,lang", [(320,"de"), (1366,"en")])
def test_account_download_and_confirm_browser(page, live_url, width, lang):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.set_viewport_size({"width":width, "height":830})
    page.goto(live_url + "/register?lang=" + lang)
    for field, value in SIGNUP.items():
        page.fill(f'input[name={field}]', value)
    page.locator("[name=accept_terms]").check()
    page.locator("button.primary").first.click()
    page.fill("input[name=code]", "12345678")
    page.locator("button.primary").first.click()
    page.wait_for_url("**/settings")
    page.goto(live_url + "/dashboard")
    if width < 680:
        page.locator(".phone-links button").click()
        page.locator('#workspace-menu a[href="/account"]').click()
    else:
        page.locator(".nav-account > button").click()
        page.locator('.nav-account a[href="/account"]').click()
    expect(page.locator(".account-data")).to_be_visible()
    with page.expect_download() as pending:
        page.locator('form[action^="/account/export"] button').click()
    with ZipFile(pending.value.path()) as bundle:
        assert bundle.testzip() is None and "manifest.json" in bundle.namelist()
        assert ("Daten" if lang == "de" else "data") in bundle.read("README.txt").decode()
    page.locator(".account-close summary").click()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator('[name="password"]').fill(SIGNUP["password"])
    page.locator('[name="confirm"]').check()
    page.locator("button.danger").click()
    expect(page.locator(".auth-success")).to_be_visible()
    assert not errors
