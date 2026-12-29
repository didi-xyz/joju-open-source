"""Approval depends on the current workspace, contact, balance and pause state."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from sqlalchemy import event

from app.automations import AutomationSettings
from app.extensions import db
from app.models import Invoice, Organization
from test_assistant import PENDING, grant, decide
from test_backend import app  # noqa: F401
from test_integrations import BODY, register


def test_changed_billing_contact_invalidates_approval(app):
    owner = register(app)
    auth, _ = grant(owner)
    customer = owner.post("/api/customers", json=BODY["customer"]).json
    body = {"action": "invoice", "data": {"customer_id": customer["id"], "items": BODY["items"]}}
    first = owner.post(PENDING, headers=auth, json=body)
    assert first.status_code == 201
    changed = owner.put(f"/api/customers/{customer['id']}", json={"email": "new@example.test"})
    assert changed.status_code == 200
    assert decide(owner, first.json["id"]).status_code == 409
    second = owner.post(PENDING, headers={**auth, "Idempotency-Key": "current"}, json=body)
    assert second.status_code == 201
    assert decide(owner, second.json["id"]).status_code == 303
    with app.app_context():
        assert Invoice.query.one().customer["email"] == "new@example.test"


def test_approval_waiting_for_company_lock_rechecks_pause(app):
    owner = register(app)
    auth, _ = grant(owner)
    req = owner.post(PENDING, headers=auth, json={"action": "invoice", "data": BODY}).json
    with owner.session_transaction() as state:
        oid = state["organization_id"]
    with app.app_context():
        postgres = db.engine.dialect.name == "postgresql"
        blocked = Event()

        def before_execute(conn, cursor, statement, *args):
            if "FROM organizations" in statement and "FOR NO KEY UPDATE" in statement:
                blocked.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            if postgres:
                db.session.query(Organization).filter_by(id=oid).with_for_update().one()
                event.listen(db.engine, "before_cursor_execute", before_execute)
                future = pool.submit(decide, owner, req["id"])
                try:
                    assert blocked.wait(8) and not future.done()
                except Exception:
                    db.session.rollback()
                    raise
                finally:
                    event.remove(db.engine, "before_cursor_execute", before_execute)
            db.session.add(AutomationSettings(organization_id=oid, paused=True, rules={}))
            db.session.commit()
            response = future.result(timeout=8) if postgres else decide(owner, req["id"])
        assert response.status_code == 409
        assert not Invoice.query.count()
