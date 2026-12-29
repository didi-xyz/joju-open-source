"""Payroll history cleanup without changing booked expenses or recycling PDFs."""
from concurrent.futures import ThreadPoolExecutor

from playwright.sync_api import expect
from test_backend import app, register  # noqa: F401
from test_integrations import headers, new_key
from test_management import workspace  # noqa: F401
from test_payroll import API, PEOPLE, confirm, employee, review
from test_payroll_ui import employee as create_employee, fits_screen
from test_workspace_api import permit

from app.extensions import db
from app.models import AuditEvent, Membership
from app.payroll import GeneratedPayslip, Payslip, PayslipDelivery
from app.workspace_api import PREFIX


def generate(client, person, **changes):
    result = client.post(API + "/generate", json={
        "employee_id": person["id"], "start": "2026-01-01", "end": "2026-01-31", **changes,
    })
    assert result.status_code == 200, result.status_code
    return int(result.headers["X-Payslip-ID"])


def selection(*copies):
    return {"slips": [{key: row[key] for key in ("generated", "id", "created_at")} for row in copies]}


def test_delete_generated_and_voided_atomic_and_no_reused_links(app):
    owner = register(app)
    p = employee(owner)
    history = f"{PEOPLE}/{p['id']}/history"
    original, = confirm(owner, review(owner, p["id"])[0])
    generated_id = generate(owner, p)
    with owner.session_transaction() as state:
        oid = state["organization_id"]
    with app.app_context():
        for i, reference in enumerate(({"payslip_id": original["id"]}, {"generated_id": generated_id})):
            db.session.add(PayslipDelivery(organization_id=oid, **reference, request_hash=str(i) * 64,
                                           sender="pay@example.test", last_id=0, status="accepted"))
        db.session.commit()
    rows = owner.get(history).json
    assert len(rows) == 2 and all(r["can_delete"] == r["generated"] for r in rows)
    expenses = "/api/expenses?month=2026-01&currency=CHF"
    cost = owner.get(expenses).json["total"]
    assert owner.delete(history, json=selection(*rows)).status_code == 409
    assert owner.get(expenses).json["total"] == cost and owner.get(history).json == rows
    with app.app_context():
        assert PayslipDelivery.query.count() == 2

    url = f"{API}/{original['id']}"
    assert owner.post(url + "/void", json={"reason": "Wrong bonus"}).status_code == 200
    assert owner.get(expenses).json["total"] == "0"
    rows = owner.get(history).json
    assert all(r["can_delete"] for r in rows)
    assert owner.delete(history, json=selection(*rows)).status_code == 204
    assert owner.get(history).json == []
    with app.app_context():
        assert not (PayslipDelivery.query.count() or Payslip.query.count() or GeneratedPayslip.query.count())
        assert AuditEvent.query.filter_by(action="payslip_deleted").count() == 2
    assert owner.get(f"{API}/generated/{generated_id}").status_code == 404
    assert generate(owner, p) > generated_id
    current, = confirm(owner, review(owner, p["id"])[0])
    assert current["revision"] == 2 and current["id"] > original["id"]
    assert owner.get(expenses).json["total"] == cost
    assert owner.get(f"/payroll/{original['id']}.pdf").status_code == 404
    assert owner.get(f"/payroll/generated/{generated_id}.pdf").status_code == 404
    assert owner.delete(history, json=selection(*rows)).status_code == 404


def test_cleanup_grants_and_stale_employee_selection(app):
    owner = register(app)
    p = employee(owner)
    another = employee(owner, name="Ben")
    history = f"{PEOPLE}/{p['id']}/history"
    generate(owner, p)
    slip, = owner.get(history).json
    data = selection(slip)
    other = register(app, "staff@example.test")
    assert other.delete(history, json=data).status_code == 404
    assert app.test_client().delete(history, json=data).status_code == 401
    assert owner.delete(f"{PEOPLE}/{another['id']}/history", json=data).status_code == 404
    assert owner.delete(history, json=selection(dict(slip, created_at="stale"))).status_code == 409
    for body in ({}, {"slips": []}, {"slips": [{}]}, selection(slip, slip), selection(dict(slip, generated="true"))):
        assert owner.delete(history, json=body).status_code == 422
    assert owner.get(history).json == [slip]
    with owner.session_transaction() as state:
        oid = state["organization_id"]
    with other.session_transaction() as state:
        uid = int(state["_user_id"])
        state["organization_id"] = oid
    with app.app_context():
        db.session.add(Membership(user_id=uid, organization_id=oid, role="editor", permissions=["payroll"]))
        db.session.commit()
    assert not other.get(history).json[0]["can_delete"]
    assert other.delete(history, json=data).status_code == 403
    generate(other, p, bonus=10)
    personal = next(r for r in other.get(history).json if r["can_delete"])
    assert other.delete(history, json=selection(personal)).status_code == 204
    generate(other, p, bonus=20)
    personal = next(r for r in other.get(history).json if r["can_delete"])
    with app.app_context():
        db.session.get(Membership, (uid, oid)).permissions = ["statistics"]
        db.session.commit()
    assert other.delete(history, json=selection(personal)).status_code == 403
    assert owner.delete(history, json=selection(personal)).status_code == 204
    assert owner.get(history).json == [slip]


def test_workspace_api_deletes_only_with_full_workspace_access(app):
    owner = register(app)
    p = employee(owner)
    generate(owner, p)
    url = f"{PREFIX}/payroll/employees/{p['id']}/history"
    client = app.test_client()
    full, _ = permit(owner)
    limited, _ = new_key(owner)
    slip, = client.get(url, headers=full).json
    assert slip["can_delete"]
    assert client.delete(url, headers=headers(limited), json=selection(slip)).status_code == 403
    assert client.delete(url, headers=full, json=selection(slip)).status_code == 204
    assert client.get(url, headers=full).json == []


def test_delete_history_concurrently_keeps_new_documents(app):
    owner = register(app)
    p = employee(owner)
    history = f"{PEOPLE}/{p['id']}/history"
    generate(owner, p)
    generate(owner, p, bonus=10)
    reviewed = selection(*owner.get(history).json)
    new_id = generate(owner, p, bonus=20)
    with owner.session_transaction() as current:
        saved = dict(current)

    def cleanup(_):
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(saved)
        return client.delete(history, json=reviewed).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(cleanup, range(2))) == [204, 404]
    assert [r["id"] for r in owner.get(history).json] == [new_id]


def test_phone_history_confirm_and_cancel(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 320, "height": 720})
    page.goto(live_url + "/payroll")
    create_employee(page, "Elena Pauli")
    sheet = page.locator(".pr-generator")
    for i in range(2):
        with page.expect_download():
            sheet.get_by_role("button", name="Create PDF").click()
        if i == 0:
            sheet.get_by_role("button", name="Previous month").click()
    page.locator(".pr-tabs").get_by_text("History").click()
    expect(page.locator(".pr-history")).to_have_count(2)
    fits_screen(page)
    page.get_by_role("button", name="Delete payslip").first.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Elena Pauli")
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator(".pr-history")).to_have_count(2)
    page.get_by_role("button", name="Clear history").click()
    expect(dialog.locator(".pr-money")).to_have_count(2)
    fits_screen(page)
    dialog.get_by_role("button", name="Delete", exact=True).click()
    expect(page.locator(".pr-history")).to_have_count(0)
    page.reload()
    page.locator(".pr-tabs").get_by_text("History").click()
    expect(page.get_by_text("No payslips issued yet.")).to_be_visible()
