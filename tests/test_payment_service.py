"""Manual and bank payments share the same accounting and audit rules."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest
from flask_login import login_user
from flask_migrate import downgrade, upgrade
from werkzeug.exceptions import Conflict, NotFound

from app import create_app
from app.access import scoped
from app.extensions import db
from app.i18n import business_today
from app.models import AuditEvent, Invoice, Membership, Payment, User
from app.payment_service import register_payment
from test_backend import app, issue, register  # noqa: F401
from test_reports import csv_rows


def test_bank_migration_keeps_existing_payments_and_guards_reversals(tmp_path):
    site = create_app({
        "TESTING": True, "RATELIMIT_ENABLED": False, "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'bank-migration.db'}",
    })
    try:
        with site.app_context():
            upgrade()
        c = register(site)
        path, doc = issue(c)
        payment = c.post(path + "/payments", json={"amount": "23.05", "reference": "old"}).json["payments"][0]
        with site.app_context():
            # A new registration has evidence a downgrade must not discard.
            from app.agreements import Acceptance
            with pytest.raises(SystemExit) as refused:
                downgrade(revision="e10ac3607d24")
            assert "acceptance history" in str(refused.value.__context__)
            # Model the original legacy payment fixture in this disposable test DB.
            assert Acceptance.query.count() == 1
            Acceptance.query.delete()
            db.session.commit()
            downgrade(revision="e10ac3607d24")
            with db.engine.begin() as conn:
                assert conn.exec_driver_sql(
                    "SELECT id, invoice_id, amount, reference FROM payments"
                ).one() == (payment["id"], doc["id"], 23050, "old")
            upgrade()
            assert db.session.execute(db.text("PRAGMA foreign_keys")).scalar() == 1
            assert not db.session.execute(db.text("PRAGMA foreign_key_check")).all()
        assert c.get("/api/payments").json == [payment]
        with site.test_request_context():
            login_user(User.query.one())
            prior = scoped(Payment).one()
            register_payment(prior.invoice, {"amount": "23.05"}, reversal_of=prior)
            db.session.commit()
            db.session.remove()
            with pytest.raises(SystemExit) as refused:
                downgrade(revision="e10ac3607d24")
            assert refused.value.code == 1 and "reversals" in str(refused.value.__context__)
            assert not db.session.execute(db.text("PRAGMA foreign_key_check")).all()
            assert Payment.query.count() == 2
    finally:
        with site.app_context():
            db.engine.dispose()


def test_reversal_reopens_invoice_and_reallocates_reminder_fees(app):
    c = register(app)
    path, doc = issue(c)
    assert c.post(path + "/reminders", json={
        "version": doc["version"], "level": 1, "fee": "5.50",
    }).status_code == 201
    with app.test_request_context():
        login_user(User.query.one())
        invoice = scoped(Invoice).with_for_update().one()
        payment = register_payment(invoice, {"amount": "100", "reference": "bank"})
        db.session.commit()
        original_id = payment.id
    paid = c.post(path + "/payments", json={"amount": "13.60"}).json
    assert paid["status"] == "paid"
    remaining_id = paid["payments"][1]["id"]
    assert c.get(f"/payments/{original_id}/receipt").mimetype == "application/pdf"

    with app.test_request_context():
        login_user(User.query.one())
        invoice = scoped(Invoice).with_for_update().one()
        original = db.session.get(Payment, original_id)
        reversal = register_payment(invoice, {"amount": "100.00"}, reversal_of=original)
        db.session.commit()
        reversal_id = reversal.id
        assert invoice.paid == Decimal("13.60") and invoice.fees_paid == 0
        assert sum(p.amount for p in invoice.payments) == invoice.received
        assert scoped(AuditEvent).filter_by(action="payment_reversed").count() == 1
    state = c.get(path).json
    assert state["status"] == "partial"
    assert state["totals"]["paid"] == "13.60" and state["totals"]["balance"] == "100.00"
    assert state["version"] > paid["version"]
    assert state["payments"][0]["reversed"] and not state["payments"][1]["reversed"]
    entries = c.get("/api/payments").json
    assert entries[0]["reverses_id"] == original_id and entries[0]["amount"] == "-100.00"
    assert c.get(f"/payments/{original_id}/receipt").status_code == 409
    assert c.get(f"/payments/{reversal_id}/receipt").status_code == 409
    assert c.get(f"/payments/{remaining_id}/receipt").mimetype == "application/pdf"
    row, = csv_rows(c)
    assert (row["Paid"], row["Balance"], row["Status"]) == ("13.60", "100.00", "partial")
    assert c.get("/statistics/export.zip").data.startswith(b"PK")
    with app.app_context():
        assert db.engine.pool.checkedout() == 0  # Both report streams released their connections.
    assert c.post(path + "/payments", json={"amount": "100"}).json["status"] == "paid"
    with app.app_context():
        invoice = Invoice.query.one()
        assert invoice.paid == Decimal("108.10") and invoice.fees_paid == Decimal("5.50")


def test_invalid_and_repeated_reversals_cannot_change_balances(app):
    c = register(app)
    path, doc = issue(c)
    with app.test_request_context():
        login_user(User.query.one())
        invoice = scoped(Invoice).with_for_update().one()
        original = register_payment(invoice, {"amount": "108.10"})
        db.session.flush()
        for data in ({"amount": "1"}, {"amount": "108.10", "currency": "EUR"},
                     {"amount": "108.10", "date": (business_today() - timedelta(days=1)).isoformat()}):
            with pytest.raises(ValueError):
                register_payment(invoice, data, reversal_of=original)
        assert invoice.balance == 0 and scoped(Payment).count() == 1
        reversal = register_payment(invoice, {"amount": "108.10"}, reversal_of=original)
        with pytest.raises(Conflict):
            register_payment(invoice, {"amount": "108.10"}, reversal_of=original)
        db.session.commit()
        assert invoice.balance == invoice.total
        for row in (original, reversal):
            with pytest.raises(Conflict):
                register_payment(invoice, {"amount": "108.10"}, reversal_of=row)
    assert c.get(path).json["status"] == "issued"
    assert c.post(path + "/payments", json={"version": doc["version"], "amount": "1"}).status_code == 409
    for data in ({"amount": "-1"}, {"amount": "1", "currency": "USD"},
                 {"amount": "1", "reverses_id": 1}, {"amount": "1.001"}):
        assert c.post(path + "/payments", json=data).status_code == 422
    assert len(c.get("/api/payments").json) == 2
    with app.app_context():
        member = Membership.query.one()
        member.role, member.permissions = "editor", ["invoices"]
        db.session.commit()
    visible = c.get(path).json
    assert visible["payments"] == []
    assert not any(event["action"].startswith("payment") for event in visible["history"])


def test_service_keeps_workspace_boundaries_and_rolls_back_with_caller(app):
    first, second = register(app), register(app, "another@example.test")
    path, doc = issue(first)
    other_path, other_doc = issue(second)
    payment = second.post(other_path + "/payments", json={"amount": "10"}).json["payments"][0]
    with app.test_request_context():
        login_user(User.query.filter_by(email="owner@work.test").one())
        other_invoice = db.session.get(Invoice, other_doc["id"])
        other_payment = db.session.get(Payment, payment["id"])
        invoice = scoped(Invoice).filter_by(id=doc["id"]).with_for_update().one()
        with pytest.raises(NotFound):
            register_payment(other_invoice, {"amount": "10"})
        with pytest.raises(NotFound):
            register_payment(invoice, {"amount": "10"}, reversal_of=other_payment)
        register_payment(invoice, {"amount": "30"})
        db.session.flush()
        assert invoice.balance == Decimal("78.10")
        with pytest.raises(ValueError):
            register_payment(invoice, {"amount": "90"})
        db.session.rollback()
    assert first.get(path).json["totals"]["paid"] == "0.00"
    assert first.get("/api/payments").json == []
    assert first.get(f"/payments/{payment['id']}/receipt").status_code == 404
    assert second.get(other_path).json["totals"]["paid"] == "10.00"


def test_concurrent_payment_with_one_invoice_version_posts_once(app):
    client = register(app)
    path, doc = issue(client)
    cookie = client.get_cookie(app.config["SESSION_COOKIE_NAME"])

    def pay(_):
        c = app.test_client()
        c.set_cookie(cookie.key, cookie.value)
        return c.post(path + "/payments", json={"amount": "5", "version": doc["version"]}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(pay, range(2))) == [200, 409]
    assert client.get(path).json["totals"]["paid"] == "5.00"
    assert len(client.get("/api/payments").json) == 1
