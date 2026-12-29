"""Run against both the default isolated SQLite and per-test PostgreSQL schemas."""
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from email import message_from_bytes, policy
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

from pypdf import PdfReader

from app.extensions import db
from app.models import AuditEvent, Membership
from app.payroll import Employee, GeneratedPayslip, Payslip
from app.salary import calculate
from test_backend import app, register  # noqa: F401

API = "/api/payroll"
PEOPLE = API + "/employees"


def employee(client, **changes):
    r = client.post(PEOPLE, json={"name": "Anna Meier", "salary": "5000", "email": "anna@example.test",
                                  "language": "de", **changes})
    assert r.status_code == 201, r.json
    return r.json


def review(c, *ids, period="2026-01", **changes):
    data = {"month": period, "entries": [{"employee_id": i, **changes} for i in ids]}
    response = c.post(API + "/preview", json=data)
    assert response.status_code == 200, response.json
    return {**data, "token": response.json["token"]}, response.json["rows"]


def confirm(c, data):
    result = c.post(API + "/confirm", json=data)
    assert result.status_code == 201, result.json
    return result.json["payslips"]


def test_cost_basis_net_pay_overrides_and_partial_months(app):
    c = register(app)
    p = employee(c, accident_rate="1.25", sickness_rate="0.5", employer_rate="2", pension=200,
                 withholding=220, employer_pension=300)
    data, (result,) = review(c, p["id"], bonus=1000, allowances=230, reimbursement=40,
                             employer_extra=12, deduction=6)
    assert result["gross"] == "6230.00"
    assert [line["amount"] for line in result["deductions"]] == [
        "318.00", "66.00", "75.00", "30.00", "200.00", "220.00", "6.00"]
    assert result["net"] == "5315.00" and result["payout"] == "5355.00"
    assert result["charges"] == "816.00" and result["cost"] == "7086.00"
    assert confirm(c, data)[0]["cost"] == result["cost"]
    _, (following,) = review(c, p["id"], period="2026-02", pension=0, withholding=0)
    assert following["gross"] == "5000.00" and following["net"] == "4592.50"
    assert c.get(API).json["employees"][0]["pension"] == "200.00"
    partial = employee(c, start_date="2026-01-16", salary=16000)
    partial_preview = c.post(API + "/calculate", json={
        "employee_id": partial["id"], "start": "2026-01-01", "end": "2026-01-31",
    }).json
    assert partial_preview["partial_month"] and partial_preview["gross"] == "16000.00"
    _, (line,) = review(c, partial["id"], salary=8000)
    assert line["basis"]["days"] == 15 and line["basis"]["insured"] == "6175.00"
    assert line["warnings"] and line["gross"] == "8000.00"


def test_ceiling_catch_up_year_reset_and_manual_exclusions(app):
    c = register(app)
    p = employee(c, salary=20000)
    first, (january,) = review(c, p["id"])
    assert january["basis"]["insured"] == "12350.00"
    assert january["deductions"][1]["amount"] == "135.85"
    confirm(c, first)
    _, (february,) = review(c, p["id"], period="2026-02", salary=2000)
    assert february["basis"]["insured"] == "9650.00"
    _, (next_year,) = review(c, p["id"], period="2027-01", salary=2000)
    assert next_year["basis"]["insured"] == "2000.00"
    basis = []
    for m in range(1, 13):
        row = calculate(p, date(2027, m, monthrange(2027, m)[1]), {}, basis, "de")
        basis.append(row["basis"])
    assert sum(int(b["insured"].split(".")[0]) for b in basis) == 148200
    other = employee(c, salary=4500)
    confirm(c, review(c, other["id"], insured_base=0)[0])
    _, (salary,) = review(c, other["id"], period="2026-02")
    assert salary["basis"]["insured"] == "4500.00"


def test_official_alv_partial_year_example_and_cent_rounding(app):
    # AHV/IV leaflet 2.08, example 4. April 15 to December 29, CHF 116,200.
    person = employee(register(app), salary=13500, start_date="2026-04-15", end_date="2026-12-29")
    bases = []
    contributions = Decimal(0)
    for month in range(4, 13):
        end = date(2026, month, monthrange(2026, month)[1])
        pay = calculate(person, end, {"salary": {4: 7200, 12: 14500}.get(month)}, bases, "de")
        bases.append(pay["basis"])
        contributions += Decimal(pay["deductions"][1]["amount"])
    assert sum(row["days"] for row in bases) == 255
    assert sum(Decimal(row["insured"]) for row in bases) == 104975
    assert contributions == Decimal("1154.73")


def test_review_binds_amounts_profile_employee_and_batch(app):
    c = register(app)
    a, b = employee(c), employee(c, name="Paul")
    batch, _ = review(c, a["id"], b["id"])
    changed = {**batch, "entries": [{**item, "bonus": "300"} for item in batch["entries"]]}
    assert c.post(API + "/confirm", json=changed).status_code == 409
    assert c.post(API + "/confirm", json={**batch, "token": ""}).status_code == 409
    url = f"{PEOPLE}/{b['id']}"
    assert c.put(url, json={"version": 1, "salary": "7500"}).status_code == 200
    assert c.put(url, json={"version": 1, "salary": "500"}).status_code == 409
    assert c.post(API + "/confirm", json=batch).status_code == 409
    assert not c.get(API + "?month=2026-01").json["payslips"]
    new, _ = review(c, a["id"], b["id"])
    assert len(confirm(c, new)) == 2
    assert c.post(API + "/confirm", json=new).status_code == 409
    assert len(c.get(API + "?month=2026-01").json["payslips"]) == 2


def test_concurrent_issue_can_only_finalize_once(app):
    owner = register(app)
    run, _ = review(owner, employee(owner)["id"])
    with owner.session_transaction() as current:
        saved = dict(current)

    def submit(_):
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(saved)
        return client.post(API + "/confirm", json=run).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [201, 409]
    with app.app_context():
        assert Payslip.query.count() == 1


def test_employee_copy_unsent_email_history_and_correction(app):
    c = register(app)
    p = employee(c, job="Grafikerin", number="A-17", employer_rate="3.565", address="Testgasse 7\n3000 Bern")
    data, _ = review(c, p["id"], note="Danke <b>Anna</b>!", reimbursement=75)
    slip, = confirm(c, data)
    record = f"{PEOPLE}/{p['id']}"
    path = f"{API}/{slip['id']}"
    pdf = f"/payroll/{slip['id']}.pdf"
    assert c.put(record, json={"name": "New Name", "version": p["version"], "language": "fr"}).status_code == 200
    copy = c.get(pdf)
    assert "no-store" in copy.headers["Cache-Control"]
    document = PdfReader(BytesIO(copy.data))
    assert len(document.pages) == 1
    contents = document.pages[0].extract_text()
    for word in ("Lohnabrechnung", "A-17", "Anna Meier", "Danke <b>Anna</b>!", "Auszahlung", "ALV"):
        assert word in contents
    assert "3.565" not in contents and "New Name" not in contents
    draft = c.post(path + "/email-draft", json={})
    assert draft.status_code == 200 and draft.mimetype == "message/rfc822"
    msg = message_from_bytes(draft.data, policy=policy.default)
    assert msg["To"] == p["email"] and msg["X-Unsent"] == "1" and "Lohnabrechnung" in msg["Subject"]
    assert "https:" not in msg.get_body().get_content()
    attachment, = msg.iter_attachments()
    assert "Anna Meier" in PdfReader(BytesIO(attachment.get_content())).pages[0].extract_text()
    url = "/payroll/export.zip?month=2026-01"
    with ZipFile(BytesIO(c.get(url).data)) as batch:
        assert len(batch.namelist()) == 1 and batch.namelist()[0].endswith("-v1.pdf")
    reason = {"reason": "Correction"}
    february, = confirm(c, review(c, p["id"], period="2026-02")[0])
    assert c.post(path + "/void", json=reason).status_code == 409
    assert c.post(f"{API}/{february['id']}/void", json=reason).status_code == 200
    assert c.post(path + "/void", json=reason).status_code == 200
    assert c.get(url).status_code == 404
    assert c.post(path + "/email-draft", json={}).status_code == 409
    assert "storniert" in PdfReader(BytesIO(c.get(pdf).data)).pages[0].extract_text().casefold()
    assert c.post(API + "/confirm", json=data).status_code == 409
    corrected, = confirm(c, review(c, p["id"], salary=5200)[0])
    assert corrected["revision"] == 2 and corrected["name"] == "New Name"
    assert "Fiche de salaire" in PdfReader(BytesIO(c.get(f"/payroll/{corrected['id']}.pdf").data)).pages[0].extract_text()
    assert c.put(record, json={"version": 2, "archived": True}).status_code == 200
    history = c.get(record + "/history").json
    assert [s["voided"] for s in history] == [True, False, True]
    assert history[-1]["reason"] == reason["reason"]


def test_payroll_access_and_tenant_isolation(app):
    c = register(app)
    person = employee(c)
    run, _ = review(c, person["id"])
    slip, = confirm(c, run)
    other = register(app, "elsewhere@example.test")
    pdf = f"/payroll/{slip['id']}.pdf"
    path = f"{API}/{slip['id']}"
    history = f"{PEOPLE}/{person['id']}/history"
    assert app.test_client().get(API).status_code == 401
    assert other.get(API + "?month=2026-01").json == {"employees": [], "payslips": []}
    for url in (pdf, history, "/payroll/export.zip?month=2026-01"):
        assert other.get(url).status_code == 404
    assert other.post(path + "/email-draft", json={}).status_code == 404
    assert other.post(path + "/void", json={"reason": "no"}).status_code == 404
    assert other.post(API + "/confirm", json=run).status_code == 404
    assert other.put("/api/profile", json={"country": "DE"}).status_code == 200
    assert other.post(PEOPLE, json={"name": "Test", "salary": "5000"}).status_code == 403
    assert other.get("/payroll").status_code == 403
    for role, permissions in (("viewer", None), ("editor", None), ("editor", ["expenses", "statistics"])):
        with app.app_context():
            membership = Membership.query.order_by(Membership.user_id).first()
            membership.role, membership.permissions = role, permissions
            db.session.commit()
        for url in ("/payroll", pdf, API, history, "/payroll/export.zip?month=2026-01"):
            assert c.get(url).status_code == 403
        for url in (path + "/email-draft", path + "/void", API + "/confirm", PEOPLE):
            assert c.post(url, json={}).status_code == 403


def test_invalid_dates_duplicates_amounts_and_input_are_rejected(app):
    c = register(app)
    for attrs in ({"name": " "}, {"salary": "-100"}, {"salary": "0"}, {"pension": "1.001"},
                  {"sickness_rate": "101"}, {"email": "broken"}, {"start_date": "2026-02-31"},
                  {"start_date": "2026-03-01", "end_date": "2026-02-27"}):
        assert c.post(PEOPLE, json={"salary": "3000", "name": "A", **attrs}).status_code == 422
    p = employee(c, number="S1", start_date="2026-02-01", end_date="2026-03-31")
    assert c.post(PEOPLE, json={"salary": 200, "name": "B", "number": "S1"}).status_code == 409
    entry = {"employee_id": p["id"]}
    for month in ("2025-01", "2026-01", "2026-04", "2026-13", "2028-03", None):
        assert c.post(API + "/preview", json={"month": month, "entries": [entry]}).status_code == 422
    for entries in ([], [entry, entry], [dict(entry, employer_rate=2)], [dict(entry, deduction=6000)],
                    [dict(entry, insured_base=7000)], [dict(entry, bonus=-20)], [dict(entry, ahv_base=6000)]):
        assert c.post(API + "/preview", json={"month": "2026-02", "entries": entries}).status_code == 422


def test_recreate_sample_standalone_pdf_with_arbitrary_dates_without_double_posting(app):
    c = register(app)
    rules = [{"label": name, "kind": unit, "value": value} for name, unit, value in (
        ("AHV/IV/EO", "percent", "5.3"), ("ALV", "percent", "1.1"),
        ("Nichtberufsunfall", "percent", "1.47"), ("UVG Zusatz", "percent", "0.15"),
        ("Krankentaggeld", "percent", "0.57"), ("Pensionskasse", "fixed", "470"),
        ("Quellensteuer", "percent", "9.23"),
    )]
    person = employee(c, salary=8000, deductions=rules)
    data = {"employee_id": person["id"], "start": "2024-10-01", "end": "2024-10-31"}
    row = c.post(API + "/calculate", json=data).json
    assert row["gross"] == "8000.00" and row["net"] == "6104.40"
    assert [r["amount"] for r in row["deductions"]] == [
        "424.00", "88.00", "117.60", "12.00", "45.60", "470.00", "738.40"]
    assert not row["bookable"] and not row["regular"]
    history = f"{PEOPLE}/{person['id']}/history"
    assert not c.get(history).json
    response = c.post(API + "/generate", json=data)
    assert response.mimetype == "application/pdf" and "no-store" in response.headers["Cache-Control"]
    doc = PdfReader(BytesIO(response.data))
    assert len(doc.pages) == 1
    content = doc.pages[0].extract_text()
    assert "Oktober 2024" in content and "UVG Zusatz" in content
    assert "6’104.40" in content.replace("'", "’")
    generated = response.headers["X-Payslip-ID"]
    assert c.post(API + "/generate", json=data).headers["X-Payslip-ID"] == generated
    assert len(c.get(history).json) == 1
    edited = {**data, "end": "2024-10-17", "salary": 4000, "deductions": []}
    assert c.post(API + "/generate", json=edited).headers["X-Payslip-ID"] != generated
    assert len(c.get(history).json) == 2
    assert not c.get(API + "?month=2026-01").json["payslips"]
    assert c.get("/api/expenses?month=2024-10&currency=CHF").json["total"] == "0"
    assert c.put(f"{PEOPLE}/{person['id']}", json={"version": person["version"], "name": "New Name"}).status_code == 200
    assert content == PdfReader(BytesIO(c.get(f"/payroll/generated/{generated}.pdf").data)).pages[0].extract_text()
    url = f"{API}/generated/{generated}"
    assert c.get(url).json["salary"] == "8000.00"
    mail = c.post(url + "/email-draft", json={})
    msg = message_from_bytes(mail.data, policy=policy.default)
    assert msg["To"] == person["email"] and msg["X-Unsent"] == "1"
    assert next(msg.iter_attachments()).get_content().startswith(b"%PDF")
    foreign = register(app, "outside@example.test")
    assert foreign.get(url).status_code == 404
    assert foreign.get(f"/payroll/generated/{generated}.pdf").status_code == 404
    assert foreign.post(url + "/email-draft", json={}).status_code == 404
    assert foreign.post(API + "/generate", json=data).status_code == 404


def test_hourly_pay_custom_rules_book_once_same_amount_as_generator(app):
    c = register(app)
    person = employee(c, salary="0", pay_type="hourly", hourly_rate="37.50",
                      deductions=[{"label": "UVG Zusatz", "kind": "percent", "value": "0.75"},
                                  {"label": "Beiträge", "kind": "fixed", "value": "11.50"}])
    data = dict(employee_id=person["id"], start="2026-01-01", end="2026-01-31", hours="152.25")
    result = c.post(API + "/calculate", json=data).json
    assert result["earnings"][0]["hours"] == "152.25" and result["gross"] == "5709.38"
    assert result["net"] == "5655.06" and result["bookable"]
    run, (preview,) = review(c, person["id"], hours="152.25")
    assert preview["net"] == result["net"]
    confirmed, = confirm(c, run)
    updated = c.post(API + "/calculate", json=data).json
    assert not updated["bookable"] and updated["net"] == result["net"]
    assert c.post(API + "/generate", json=data).status_code == 200
    assert c.post(API + "/generate", json=dict(data, hours="170")).status_code == 200
    assert c.get("/api/expenses?month=2026-01&currency=CHF").json["total"] == confirmed["cost"].rstrip("0").rstrip(".")
    assert len(c.get(API + "?month=2026-01").json["payslips"]) == 1


def test_generator_strict_parameters_and_snapshot_isolation(app):
    c = register(app)
    person = employee(c, pay_type="hourly", hourly_rate="50.10", salary=0)
    data = dict(employee_id=person["id"], start="2026-04-01", end="2026-04-10", hours=80)
    bad = (dict(hours=""), dict(hours=0), dict(hours=-2), dict(hours="4.111"),
           dict(hours="0.01", hourly_rate="0.01", bonus=100),
           dict(hourly_rate="-7"), dict(pay_type="monthly", salary=0),
           dict(start="0000-01-01"), dict(end="2026-03-18"), dict(start="2025-02-29"),
           dict(deductions=[{"label": "A", "value": "101", "kind": "percent"}]),
           dict(deductions=[{"label": " ", "value": "1", "kind": "fixed"}]),
           dict(deductions=[{"value": "11", "kind": "other"}]), dict(deductions=None),
           dict(deductions=[{"label": "A", "value": "11", "kind": "fixed"}] * 31),
           dict(organization_id=999), dict(deductions=[{}]), dict(gross="600"))
    for invalid in bad:
        assert c.post(API + "/generate", json={**data, **invalid}).status_code == 422, invalid
    assert c.post(API + "/calculate", json=dict(data, version=999)).status_code == 409
    assert c.get(f"{PEOPLE}/{person['id']}/history").json == []


def test_saved_supplements_apply_to_generation_only_until_confirmed(app):
    c = register(app)
    person = employee(c, salary=6000, thirteenth=True, supplement=100, accident_rate="1.2",
                      pension="189.75", allowances=430, reimbursement=75)
    key = person["id"]
    assert c.get(API).json["employees"] == [person]
    data = {"employee_id": key, "start": "2026-01-01", "end": "2026-01-31"}
    pay = c.post(API + "/calculate", json=data).json
    assert [(line["code"], line["amount"]) for line in pay["earnings"]] == [
        ("salary", "6000.00"), ("thirteenth", "500.00"), ("supplement", "100.00"), ("allowances", "430.00")]
    assert pay["gross"] == "7030.00" and pay["net"] == "6338.65" and pay["payout"] == "6413.65"
    pdf = c.post(API + "/generate", json=data)
    sid = pdf.headers["X-Payslip-ID"]
    saved = c.get(f"{API}/generated/{sid}").json
    assert saved["allowances"] == "430.00" and saved["reimbursement"] == "75.00"
    assert saved["supplement"] == "100.00" and saved["thirteenth"] is True
    assert c.post(API + "/generate", json=saved).headers["X-Payslip-ID"] == sid
    batch, (row,) = review(c, key)
    assert row["basis"]["ahv"] == "6600.00" and row["payout"] == pay["payout"]
    assert row["cost"] == "7527.40"
    assert c.get("/api/expenses?month=2026-01&currency=CHF").json["total"] == "0"
    assert confirm(c, batch)[0]["cost"] == row["cost"]
    assert c.get("/api/expenses?month=2026-01&currency=CHF").json["total"] == "7527.4"
    # A one-off opt-out and later salary changes must leave the original inputs intact.
    changes = dict(thirteenth=False, supplement="0", allowances=0, reimbursement=0)
    override = c.post(API + "/calculate", json=dict(data, **changes)).json
    assert override["gross"] == "6000.00" and override["payout"] == "5354.25"
    _, (february,) = review(c, key, period="2026-02")
    assert february["payout"] == pay["payout"]
    assert c.put(f"{PEOPLE}/{key}", json=dict(version=person["version"], **changes)).status_code == 200
    assert c.post(API + "/calculate", json=saved).json["payout"] == pay["payout"]


def test_hourly_supplements_use_rounded_base_and_separate_contribution_basis(app):
    c = register(app)
    person = employee(c, pay_type="hourly", salary=0, hours="152.25", hourly_rate="37.50",
                      vacation_rate="8.33", holiday_rate="3.45", supplement="10.15", thirteenth=True,
                      allowances=215, reimbursement=70)
    data = {"employee_id": person["id"], "start": "2026-01-01", "end": "2026-01-31", "bonus": 100}
    pay = c.post(API + "/calculate", json=data).json
    assert [(line["code"], line["amount"]) for line in pay["earnings"]] == [
        ("hourly", "5709.38"), ("vacation", "475.59"), ("holiday", "196.97"), ("thirteenth", "475.78"),
        ("supplement", "10.15"), ("one_off", "100.00"), ("allowances", "215.00")]
    assert [line["rate"] for line in pay["earnings"][1:4]] == ["8.33", "3.45", ""]
    assert {line["base"] for line in pay["earnings"][1:4]} == {"5709.38"}
    _, (row,) = review(c, person["id"], bonus=100)
    assert row["basis"]["ahv"] == row["basis"]["insured"] == "6967.87"
    assert pay["gross"] == "7182.87" and pay["net"] == "6736.92"
    assert row["payout"] == pay["payout"] == "6806.92" and row["cost"] == "7698.82"
    # Monthly earnings do not inherit holiday or vacation supplements.
    monthly = c.post(API + "/calculate", json=dict(data, pay_type="monthly", salary="3000")).json
    assert not {"vacation", "holiday"} & {line["code"] for line in monthly["earnings"]}
    assert monthly["gross"] == "3575.15"
    reset = c.post(API + "/calculate", json=dict(data, vacation_rate=0, holiday_rate=0)).json
    assert reset["gross"] == "6510.31"


def test_employee_number_validation_snapshot_and_restricted_fields(app):
    c = register(app)
    # Synthetic EAN-13 with Swiss prefix. No real employee data.
    person = employee(c, ahv_number="7560000000002")
    key, formatted = person["id"], "756.0000.0000.02"
    assert person["ahv_number"] == formatted
    path = f"{PEOPLE}/{key}"
    for value in ("756.0000.0000.03", "7560000.0000.02", "1234567890128", 7560000000002, "test", []):
        invalid = c.put(path, json={"version": person["version"], "ahv_number": value})
        assert invalid.status_code == 422 and str(value) not in invalid.text
    data = dict(employee_id=key, start="2026-01-01", end="2026-01-31")
    for fields in (dict(thirteenth=1), dict(thirteenth="yes"), dict(thirteenth=None),
                   dict(vacation_rate="1.0001"), dict(holiday_rate=101), dict(holiday_rate=-1),
                   dict(supplement="1.111"), dict(supplement=-1), dict(allowances=-1), dict(reimbursement=-1)):
        assert c.put(path, json=dict(version=person["version"], **fields)).status_code == 422
        assert c.post(API + "/calculate", json=dict(data, **fields)).status_code == 422
    assert c.post(API + "/calculate", json=dict(data, ahv_number=formatted)).status_code == 422
    generated = c.post(API + "/generate", json=data)
    assert formatted not in c.get(f"{API}/generated/{generated.headers['X-Payslip-ID']}").text
    batch, _ = review(c, key)
    assert formatted not in c.post(API + "/preview", json={"month": "2026-01", "entries": [{"employee_id": key}]}).text
    confirm(c, batch)
    assert formatted not in c.get(path + "/history").text
    assert c.put(path, json={"version": person["version"], "ahv_number": ""}).json["ahv_number"] == ""
    with app.app_context():
        assert all(formatted not in str(event.details) for event in AuditEvent.query.all())
        for model in (GeneratedPayslip, Payslip):
            assert model.query.one().snapshot["employee"]["ahv_number"] == formatted


def test_old_employees_and_legacy_pdf_inputs_do_not_gain_new_allowances(app):
    c = register(app)
    person = employee(c, salary=4800)
    data = dict(employee_id=person["id"], start="2024-04-01", end="2024-04-30")
    additions = {"supplement", "thirteenth", "vacation_rate", "holiday_rate", "allowances", "reimbursement"}
    with app.app_context():
        record = Employee.query.one()
        record.details = {k: v for k, v in record.details.items() if k not in additions | {"ahv_number"}}
        db.session.commit()
    generated = c.post(API + "/generate", json=data)
    with app.app_context():
        row = GeneratedPayslip.query.one()
        inputs = {k: v for k, v in row.snapshot["inputs"].items()
                  if k not in additions or k in {"allowances", "reimbursement"}}
        legacy = {k: v for k, v in row.snapshot["employee"].items() if k not in additions | {"ahv_number"}}
        row.snapshot = {**row.snapshot, "inputs": inputs, "employee": legacy}
        old_snapshot = json.dumps(row.snapshot, sort_keys=True, separators=(",", ":")).encode()
        assert row.fingerprint == sha256(old_snapshot).hexdigest()
        db.session.commit()
    repeated = c.post(API + "/generate", json=data)
    assert repeated.headers["X-Payslip-ID"] == generated.headers["X-Payslip-ID"]
    old, = c.get(API).json["employees"]
    assert old["ahv_number"] == "" and old["thirteenth"] is False and old["supplement"] == "0.00"
    assert c.put(f"{PEOPLE}/{old['id']}", json=dict(version=old["version"], thirteenth=True,
                 supplement=50, allowances=220, reimbursement=60)).status_code == 200
    reused = c.get(f"{API}/generated/{generated.headers['X-Payslip-ID']}").json
    assert c.post(API + "/calculate", json=reused).json["gross"] == "4800.00"
    assert c.post(API + "/calculate", json=data).json["gross"] == "5470.00"
