"""Expense rules, monthly totals and receipt grants across workspaces."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from flask_login import login_user

from app.expenses import expense_rows
from app.extensions import db
from app.models import Membership, Receipt, User
from test_backend import app, register  # noqa: F401

URL = "/api/expenses"
RENT = {"label": "Office", "category": "premises", "start_date": "2024-01-31",
        "amount": "2'400,05", "currency": "CHF", "frequency": "monthly"}


def post(c, **args):
    response = c.post(URL, json={**RENT, **args})
    assert response.status_code == 201, response.json
    return response.json


def month(c, period="2024-01", code="CHF"):
    response = c.get(URL, query_string={"month": period, "currency": code})
    assert response.status_code == 200, response.json
    return response.json


def test_expense_change_stop_and_historical_balances(app):
    c = register(app)
    original = post(c)
    assert original["amount"] == "2400.05"
    url = f"{URL}/{original['id']}"
    feb = month(c, "2024-02")["rows"][0]
    assert feb["day"] == "2024-02-29"
    data = {**feb, "amount": "1500", "start_date": feb["day"]}
    assert c.put(url, json={**data, "day": "2024-02-28"}).status_code == 409
    new = c.put(url, json=data)
    assert new.status_code == 200 and new.json["id"] != original["id"]
    assert c.put(url, json=original).status_code == 409
    assert month(c)["total"] == "2400.05"
    assert month(c, "2024-02")["total"] == "1500"
    march = month(c, "2024-03")["rows"][0]
    assert march["day"] == "2024-03-31"
    assert c.delete(f"{URL}/{march['id']}", json=march).status_code == 200
    assert month(c, "2024-02")["total"] == "1500"
    assert month(c, "2024-03")["rows"] == month(c, "2026-03")["rows"] == []


def test_expense_periods_currency_and_inclusive_cutoffs(app):
    c = register(app)
    post(c, frequency="yearly", start_date="2024-02-29", end_date="2028-02-29", amount="50.05")
    post(c, frequency="quarterly", end_date="2024-07-30", amount="120", vat="9.1")
    item = post(c, frequency="once", amount="34", vat="0")
    post(c, frequency="once", currency="KWD", amount="1.235")
    assert month(c)["total"] == "154"
    assert month(c, code="KWD")["total"] == "1.235"
    assert month(c, "2024-07")["total"] == "0"
    assert month(c, "2025-02")["rows"][0]["day"] == "2025-02-28"
    assert month(c, "2028-02")["rows"][0]["day"] == "2028-02-29"
    assert not month(c, "2029-02")["rows"]
    schedules = c.get(URL + "/schedules?month=2024-03&currency=CHF")
    assert [row["day"] for row in schedules.json] == ["2024-04-30", "2025-02-28"]
    with app.test_request_context():
        login_user(User.query.one())
        rows = expense_rows(date(2024, 1, 31), date(2024, 4, 30), "CHF")
        assert [row.day for row in rows] == [date(2024, 1, 31)] * 2 + [date(2024, 2, 29), date(2024, 4, 30)]
        assert [row.vat for row in rows] == [Decimal("9.1"), Decimal(0), None, Decimal("9.1")]
        assert len(expense_rows(date(2024, 2, 1), date(2024, 4, 29))) == 1
    url = f"{URL}/{item['id']}"
    edited = c.put(url, json={**item, "amount": "31.25"})
    assert edited.status_code == 200
    assert c.delete(url, json=item).status_code == 409
    assert c.delete(url, json=edited.json).status_code == 200
    assert month(c)["total"] == "120"


def test_expense_input_rejected_atomically(app):
    c = register(app)
    for fields in (
        {"label": " "}, {"label": "one\ntwo"}, {"amount": 0}, {"vat": "2401"}, {"vat": "-3"},
        {"amount": 3.14}, {"amount": "NaN"}, {"currency": "JPY", "amount": "2.5"}, {"currency": "any"},
        {"category": "payroll"}, {"frequency": "weekly"}, {"start_date": "2024-02-31"},
        {"end_date": "2024-01-01"}, {"frequency": "once", "end_date": "2025-01-01"},
    ):
        assert c.post(URL, json={**RENT, **fields}).status_code == 422, fields
    assert c.get(URL + "?month=2024-13").status_code == 422
    assert c.get(URL + "?currency=all").status_code == 422
    assert not month(c)["rows"]


def add_receipt(app):
    with app.app_context():
        m = Membership.query.one()
        r = Receipt(organization_id=m.organization_id, uploaded_by=m.user_id,
                    filename="ticket.pdf", mime="application/pdf", content=b"x", pages=1,
                    merchant="Studio", digest="a" * 64, source="manual", day=date(2024, 1, 31),
                    period="2024-01", amount=Decimal("29.50"), currency="CHF")
        db.session.add(r)
        db.session.commit()
        return dict(frequency="once", amount="29.50", receipt_id=r.id, receipt_version=r.version)


def test_expense_receipt_once_archive_and_original_deletion(app):
    c = register(app)
    receipt = add_receipt(app)
    choices = URL + "/receipts?q=stu"
    assert c.get(choices).json["rows"][0]["amount"] == "29.5"
    assert month(c)["total"] == "0"
    assert c.post(URL, json={**RENT, **receipt, "frequency": "monthly"}).status_code == 422
    saved = post(c, **receipt)
    assert not c.get(choices).json["rows"]
    assert c.post(URL, json={**RENT, **receipt}).status_code == 409
    assert c.delete(f"{URL}/{saved['id']}", json=saved).status_code == 200
    assert len(c.get(choices).json["rows"]) == 1
    original = f"/api/receipts/{receipt['receipt_id']}"
    archived = c.put(original, json={"version": 1, "archived": True})
    assert archived.status_code == 200
    assert not c.get(choices).json["rows"]
    assert c.post(URL, json={**RENT, **receipt, "receipt_version": 2}).status_code == 409
    assert c.put(original, json={"version": 2, "archived": False}).status_code == 200
    assert c.post(URL, json={**RENT, **receipt}).status_code == 409
    post(c, **{**receipt, "receipt_version": 3})
    assert c.put(original, json={"version": 3, "archived": True}).status_code == 200
    assert month(c)["total"] == "29.5"
    assert c.delete(original, json={"version": 4}).status_code == 204
    january = month(c)
    assert january["total"] == "29.5" and january["rows"][0]["receipt_id"] is None


def test_expense_simultaneous_receipt_bookings(app):
    owner = register(app)
    data = {**RENT, **add_receipt(app)}
    with owner.session_transaction() as session:
        auth = dict(session)

    def book():
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(auth)
        return client.post(URL, json=data).status_code

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = [pool.submit(book) for _ in range(3)]
    assert sorted(f.result() for f in results) == [201, 409, 409]
    assert month(owner)["total"] == "29.5"


def test_expense_totals_follow_finalized_payroll_without_employee_details(app):
    from test_payroll import confirm, employee, review

    owner = register(app)
    post(owner, start_date="2026-01-31")
    person = employee(owner)
    data, _ = review(owner, person["id"], period="2026-01")
    assert month(owner, "2026-01")["total"] == "2400.05"
    slip = confirm(owner, data)[0]
    result = month(owner, "2026-01")
    assert Decimal(result["payroll"]) == Decimal(slip["cost"])
    assert Decimal(result["total"]) == Decimal(slip["cost"]) + Decimal("2400.05")
    assert person["name"] not in str(result)
    assert month(owner, "2026-02")["total"] == "2400.05"
    assert owner.post(f"/api/payroll/{slip['id']}/void", json={"reason": "Correction"}).status_code == 200
    assert month(owner, "2026-01")["total"] == "2400.05"


def test_expense_permissions_and_payroll_confidentiality(app, monkeypatch):
    owner = register(app)
    receipt = add_receipt(app)
    item = post(owner, **receipt)
    url = f"{URL}/{item['id']}"
    foreign = register(app, "outside@work.test")
    assert not month(foreign)["rows"]
    assert foreign.delete(url, json=item).status_code == 404
    assert foreign.post(URL, json={**RENT, **receipt}).status_code == 404
    assert not foreign.get(URL + "/receipts").json["rows"]
    monkeypatch.setattr("app.payroll.payroll_costs", lambda start, end, code: {end: Decimal("2000.55")})
    assert month(owner)["total"] == "2030.05"
    assert "payroll" not in month(owner, code="EUR")
    with app.app_context():
        grant = Membership.query.order_by(Membership.user_id).first()
        grant.role = "viewer"
        db.session.commit()
    assert month(owner)["total"] == "29.5"
    assert "payroll" not in month(owner)
    assert owner.delete(url, json=item).status_code == 403
    with app.app_context():
        grant = Membership.query.order_by(Membership.user_id).first()
        grant.role = "editor"
        grant.permissions = ["expenses"]
        db.session.commit()
    assert owner.get("/expenses").status_code == 200
    assert owner.get(URL + "/receipts").json["rows"] == []
    assert owner.post(URL, json={**RENT, **receipt}).status_code == 404
    assert month(owner)["rows"][0]["receipt_id"] is None
    assert owner.get(URL + "?workspace=999").status_code == 409
    post(owner)
    with app.app_context():
        Membership.query.order_by(Membership.user_id).first().permissions = ["receipts"]
        db.session.commit()
    for path in ("/expenses", URL, URL + "/schedules", URL + "/receipts"):
        assert owner.get(path).status_code == 403
    assert owner.post(URL, json=RENT).status_code == 403
    demo = app.test_client()
    assert demo.post("/demo").status_code == 303
    assert demo.get(URL).status_code == 200
    assert demo.post(URL, json=RENT).status_code == 201
    sample = demo.get(URL + "/receipts").json["rows"][0]
    assert sample["supplier"] == "Papeterie Alpina"
    post(demo, receipt_id=sample["id"], receipt_version=sample["version"], frequency="once")
    assert not demo.get(URL + "/receipts").json["rows"]
    assert demo.post(URL + "/receipt-upload", data={"file": (BytesIO(b"x"), "demo.pdf")}).status_code == 403
    assert demo.post("/demo/leave").status_code == 303


def upload(c, raw, name="scan.pdf"):
    return c.post(URL + "/receipt-upload", data={"file": (BytesIO(raw), name)})


def test_expense_scan_survives_cancel_review_and_duplicate(app):
    from weasyprint import HTML

    c = register(app)
    raw = HTML(string="<p>Alpine Office Supplies<br>12.04.2024<br>"
                      "Total CHF 54.05<br>MWST CHF 4.05</p>").write_pdf()
    assert upload(c, b"invalid", "fake.png").status_code == 422
    response = upload(c, raw)
    assert response.status_code == 201
    r = response.json["receipt"]
    assert r["can_file"] and r["supplier"] == "Alpine Office Supplies"
    assert (r["start_date"], r["amount"], r["vat"]) == ("2024-04-12", "54.05", "4.05")
    original = f"/expenses/receipts/{r['id']}/original"
    assert c.get(original).data == raw
    assert c.get("/api/receipts").json["total"] == 1
    assert upload(c, raw).json == {"duplicate": True, "receipt": r}
    assert c.get(URL + "/receipts").json["rows"] == [r]
    assert month(c, "2024-04")["total"] == "0"
    fields = dict(receipt_id=r["id"], receipt_version=r["version"], frequency="once", file_receipt=True,
                  start_date="2024-03-12", currency="CHF", amount="55", vat="4.05", supplier="Office Supplies")
    assert c.post(URL, json={**RENT, **fields, "note": "x" * 1500}).status_code == 422
    assert c.get("/api/receipts").json["rows"][0]["day"] == "2024-04-12"
    saved = post(c, **fields)
    assert saved["receipt_id"] == r["id"]
    receipt, = c.get("/api/receipts").json["rows"]
    assert receipt["day"] == "2024-03-12" and receipt["period"] == "2024-03"
    assert receipt["merchant"] == "Office Supplies" and receipt["amount"] == "55"
    assert c.get(f"/receipts/{r['id']}/original").data == raw
    assert upload(c, raw).status_code == 409
    assert month(c, "2024-03")["total"] == "55"
    assert not c.get(URL + "/receipts").json["rows"]
    assert c.get("/api/receipts").json["total"] == 1


def test_expense_only_upload_privacy_and_attach_to_saved_item(app, monkeypatch):
    from test_receipts import image_bytes
    from app.models import Organization

    owner = register(app)
    worker = register(app, "employee@work.test")
    with app.app_context():
        admin, staff = Membership.query.order_by(Membership.user_id).all()
        org_id = admin.organization_id
        employee_id = staff.user_id
        db.session.get(Organization, org_id).receipt_ai = True
        db.session.add(Membership(organization_id=org_id, user_id=employee_id, role="editor",
                                  permissions=["expenses"]))
        db.session.commit()
    with worker.session_transaction() as session:
        session["organization_id"] = org_id
    app.config["OPENAI_API_KEY"] = "test"
    monkeypatch.setattr("app.receipt_reader._ocr", lambda _: "")
    cloud = []
    monkeypatch.setattr("app.receipt_reader._vision", lambda images: cloud.append(images))
    private_data = image_bytes("red")
    private = upload(owner, private_data, "private.png").json["receipt"]
    assert worker.get(URL + "/receipts").json["rows"] == []
    assert worker.get(f"/expenses/receipts/{private['id']}/original").status_code == 404
    assert worker.get("/api/receipts").status_code == 403
    assert upload(worker, private_data, "private.png").status_code == 409
    assert worker.post(URL, json={**RENT, "frequency": "once", "receipt_id": private["id"],
                                  "receipt_version": private["version"]}).status_code == 404
    image = image_bytes("blue")
    result = upload(worker, image, "own.png")
    assert result.status_code == 201 and not cloud
    item = result.json["receipt"]
    assert worker.get(URL + "/receipts").json["rows"] == [item]
    assert worker.get(f"/expenses/receipts/{item['id']}/original").data == image
    assert owner.get(f"/receipts/{item['id']}/original").data == image
    saved = post(worker, frequency="once")
    updated = worker.put(f"{URL}/{saved['id']}", json={
        **saved, "receipt_id": item["id"], "receipt_version": item["version"], "file_receipt": True,
    })
    assert updated.status_code == 200
    assert month(owner)["rows"][0]["receipt_id"] == item["id"]
    assert month(worker)["rows"][0]["receipt_id"] == item["id"]
    assert owner.get("/api/receipts?folder=2024-01").json["rows"][0]["amount"] == "2400.05"
    with app.app_context():
        db.session.get(Membership, (employee_id, org_id)).permissions = ["projects"]
        db.session.commit()
    assert worker.get(f"/expenses/receipts/{item['id']}/original").status_code == 403
    assert upload(worker, image).status_code == 403


def test_expense_cannot_upload_after_revocation_during_ocr(app, monkeypatch):
    from test_receipts import image_bytes

    c = register(app)

    def revoke(image):
        with app.app_context():
            member = Membership.query.one()
            member.role = "editor"
            member.permissions = ["invoices"]
            db.session.commit()
        return ""

    monkeypatch.setattr("app.receipt_reader._ocr", revoke)
    assert upload(c, image_bytes()).status_code == 403
    with app.app_context():
        assert Receipt.query.count() == 0


@pytest.mark.parametrize("frequency,days,selected", [
    ("monthly", ["2024-01-31", "2024-02-29", "2024-03-31", "2024-04-30"], 0),
    ("monthly", ["2024-01-31", "2024-02-29", "2024-03-31", "2024-04-30"], 1),
    ("monthly", ["2025-01-31", "2025-02-28", "2025-03-31", "2025-04-30"], 3),
    ("quarterly", ["2024-11-30", "2025-02-28", "2025-05-30", "2025-08-30"], 1),
    ("yearly", ["2024-02-29", "2025-02-28", "2026-02-28", "2027-02-28", "2028-02-29"], 1),
    ("monthly", ["9999-11-30", "9999-12-30"], 1),
    ("monthly", ["9999-12-31"], 0),
])
def test_receipt_changes_only_selected_recurrence(app, frequency, days, selected):
    c = register(app)
    receipt = add_receipt(app)
    post(c, frequency=frequency, start_date=days[0], end_date=days[-1], amount="500")
    occurrence, = month(c, days[selected][:7])["rows"]
    url = f"{URL}/{occurrence['id']}"
    data = {**occurrence, **receipt, "frequency": frequency, "receipt_for_day": True,
            "label": "Actual cost", "start_date": occurrence["day"]}
    for invalid in ({"end_date": ""}, {"frequency": "once"}, {"receipt_for_day": False}):
        assert c.put(url, json={**data, **invalid}).status_code == 422
    result = c.put(url, json=data)
    assert result.status_code == 200
    assert result.json["frequency"] == "once" and result.json["receipt_id"] == receipt["receipt_id"]
    assert c.put(url, json=data).status_code == 409
    with app.test_request_context():
        login_user(User.query.one())
        rows = expense_rows(date.fromisoformat(days[0]), date.fromisoformat(days[-1]), "CHF")
        assert [row.day.isoformat() for row in rows] == days
        for index, row in enumerate(rows):
            if index == selected:
                assert row.receipt_id == receipt["receipt_id"] and row.amount == Decimal("29.50")
            else:
                assert row.receipt_id is None and row.amount == Decimal(500) and row.label == RENT["label"]
