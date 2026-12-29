"""Exercise the HTTP contract on both SQLite and temporary PostgreSQL schemas."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

import pytest

from app.extensions import db
from app.models import BankImport, BankIdentifier, Membership, Payment
from test_backend import app, draft, register  # noqa: F401
from test_integrations import KEYS, headers, new_key

BASE = "/api/bank-imports"
EXTERNAL = "/api/v1/bank-imports"
ACCOUNT = "CH9300762011623852957"
QR = "CH4431999123000889012"
SAMPLE = Path("app/static/api/camt-example.xml").read_bytes()


def profile(client, account=ACCOUNT, **extra):
    return client.put("/api/profile", json={
        "address": "Parkweg 4", "postal_code": "8001", "city": "Zürich", "country": "CH",
        "iban": account, "branding": {"swiss_qr": True}, **extra,
    })


def invoice(client, amount="100", currency="CHF"):
    initial = draft(client)
    url = f'/api/invoices/{initial["id"]}'
    saved = client.put(url, json={
        "version": initial["version"], "customer": {"name": "Client AG"}, "currency": currency,
        "issue_date": "2026-01-01", "due_date": "2026-01-31",
        "items": [{"name": "Work", "price": amount, "quantity": "1", "tax": "0"}],
    })
    assert saved.status_code == 200, saved.text
    doc = client.post(url + "/issue", json={"version": saved.json["version"]})
    assert doc.status_code == 200, doc.text
    return doc.json


def entry(ref="", amount="100.00", bank="bank-1", *, reversal=False, original="", day="2026-01-13"):
    direction = "DBIT" if reversal else "CRDT"
    kind = "<Cd>SCOR</Cd>" if ref.startswith("RF") else "<Prtry>QRR</Prtry>"
    reverse = "<RvslInd>true</RvslInd>" if reversal else ""
    return f"""<Ntry><Amt Ccy="CHF">{amount}</Amt><CdtDbtInd>{direction}</CdtDbtInd>{reverse}
        <Sts><Cd>BOOK</Cd></Sts><BookgDt><Dt>{day}</Dt></BookgDt>
        <NtryDtls><TxDtls><Refs><AcctSvcrRef>{bank}</AcctSvcrRef>
        <OrgnlAcctSvcrRef>{original}</OrgnlAcctSvcrRef></Refs>
        <RltdPties><Dbtr><Pty><Nm>Personal Name</Nm></Pty></Dbtr></RltdPties>
        <RmtInf><Strd><CdtrRefInf><Tp><CdOrPrtry>{kind}</CdOrPrtry></Tp><Ref>{ref}</Ref>
        </CdtrRefInf><AddtlRmtInf>Private text</AddtlRmtInf></Strd></RmtInf>
        </TxDtls></NtryDtls></Ntry>"""


def xml(*entries, account=ACCOUNT):
    return f"""<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08">
       <BkToCstmrStmt><Stmt><Acct><Id><IBAN>{account}</IBAN></Id><Ccy>CHF</Ccy></Acct>
       {"".join(entries)}</Stmt></BkToCstmrStmt></Document>""".encode()


def upload(client, raw, token=None, choices=None, auth=None, expected=None):
    path = EXTERNAL if auth is not None else BASE
    form = {"file": (BytesIO(raw), "sample.xml"), "choices": json.dumps(choices or {})}
    if token is not None:
        form["token"] = token
    result = client.post(path + ("/confirm" if token is not None else "/preview"), data=form, headers=auth)
    assert result.status_code == (expected or (201 if token is not None else 200)), result.text[:500]
    return result.json


@pytest.fixture
def company(app):
    client = register(app)
    assert profile(client).status_code == 200
    return client


def test_preview_confirmation_replay_and_history(company):
    c = company
    doc = invoice(c)
    assert doc["payment_reference"]["value"] == "RF740001"
    preview = upload(c, SAMPLE)
    assert preview["rows"][0]["status"] == "matched"
    assert c.get(BASE).json == c.get("/api/payments").json == []
    result = upload(c, SAMPLE, preview["token"])
    assert result["applied_count"] == 1 and ACCOUNT not in str(result)
    assert c.get(BASE).json[0]["id"] == result["id"]
    assert c.get(BASE + "/" + str(result["id"])).json == result
    assert upload(c, SAMPLE, preview["token"], expected=200) == result
    assert c.get(f'/api/invoices/{doc["id"]}').json["status"] == "paid"
    assert upload(c, SAMPLE)["rows"][0]["status"] == "duplicate"
    other_format = xml(entry("RF740001", bank="JOJU-DEMO-PAYMENT-01"))
    assert upload(c, other_format)["rows"][0]["status"] == "duplicate"
    assert len(c.get("/api/payments").json) == 1


def test_qr_iban_link_and_mismatched_accounts(company):
    c = company
    assert profile(c, QR).status_code == 200
    doc = invoice(c)
    qrr = doc["payment_reference"]["value"]
    source = xml(entry(qrr)).replace(b"<Ntry>", f"<Ntry><NtryRef>{QR}</NtryRef>".encode())
    upload(c, source, expected=422)
    assert profile(c, QR, statement_iban="bad").status_code == 422
    assert profile(c, QR, statement_iban=ACCOUNT).status_code == 200
    preview = upload(c, source)
    assert preview["rows"][0]["status"] == "matched"
    assert preview["rows"][0]["reference"] == qrr
    assert "statement_iban" not in draft(c)["business"]
    upload(c, xml(entry(qrr), account="CH5800791123000889012"), expected=422)
    upload(c, source.replace(QR.encode(), b"CH5800791123000889012"), expected=422)
    upload(c, source, preview["token"])


def test_batch_partial_manual_skip_overpayment_and_reimport(company):
    c = company
    first, second = invoice(c), invoice(c)
    ref = first["payment_reference"]["value"]
    data = xml(entry(ref, "40"), entry(ref, "65", "b2"), entry("", "45", "b3"), entry("", "10", "b4"))
    rows = upload(c, data)["rows"]
    assert [r["status"] for r in rows] == ["partial", "overpaid", "unmatched", "unmatched"]
    assert [r["selected"] for r in rows] == [True, False, False, False]
    assert rows[1]["balance"] == "60.00" and rows[1]["excess"] == "5.00"
    assignments = {1: True, 2: second["id"], 3: False}
    preview = upload(c, data, choices=assignments)
    assert preview["rows"][2]["remaining"] == "55.00"
    assert preview["rows"][3]["status"] == "skipped"
    upload(c, data, preview["token"], expected=409)
    result = upload(c, data, preview["token"], assignments)
    assert "Personal Name" not in str(result) and "Private text" not in str(result)
    assert result["applied_count"] == 3 and result["rows"][1]["applied"] == "60.00"
    assert c.get(f'/api/invoices/{first["id"]}').json["totals"]["balance"] == "0.00"
    assert c.get(f'/api/invoices/{second["id"]}').json["totals"]["balance"] == "55.00"
    extra = {3: second["id"]}
    preview = upload(c, data, choices=extra)
    assert [r["status"] for r in preview["rows"]] == ["duplicate"] * 3 + ["partial"]
    upload(c, data, preview["token"], extra)
    assert len(c.get("/api/payments").json) == 4
    # A full return of the gross amount reopens only the amount Joju applied.
    refund = xml(entry(ref, "65", "r2", reversal=True, original="b2"))
    preview = upload(c, refund)
    assert preview["rows"][0]["applied"] == "-60.00"
    upload(c, refund, preview["token"])
    assert c.get(f'/api/invoices/{first["id"]}').json["totals"]["balance"] == "60.00"


def test_returns_require_unique_original_amount_and_correct_reference(company):
    c = company
    ref = invoice(c)["payment_reference"]["value"]
    ref2 = invoice(c)["payment_reference"]["value"]
    data = xml(entry(ref))
    upload(c, data, upload(c, data)["token"])
    for row in (entry(ref, "40", "r", reversal=True, original="bank-1"),
                entry(ref2, "100", "r", reversal=True, original="bank-1"),
                entry(ref, "100", "r", reversal=True, original="unknown"),
                entry(ref, "100", "r", reversal=True, original="bank-1", day="2026-01-12")):
        preview = upload(c, xml(row))
        assert preview["rows"][0]["status"] == "unmatched_reversal"
        upload(c, xml(row), preview["token"], expected=422)
    reverse = xml(entry(ref, bank="bank-1", reversal=True))
    upload(c, reverse, upload(c, reverse)["token"])
    assert upload(c, reverse)["rows"][0]["status"] == "duplicate"
    assert upload(c, xml(entry(ref, bank="b3", reversal=True, original="bank-1")))["rows"][0]["status"] == "duplicate"
    assert [p["amount"] for p in c.get("/api/payments").json] == ["-100.00", "100.00"]
    assert upload(c, data)["rows"][0]["status"] == "duplicate"


def test_same_file_credit_and_return_and_updated_balance(company):
    doc = invoice(company)
    ref = doc["payment_reference"]["value"]
    data = xml(entry(ref), entry("", bank="r1", reversal=True, original="bank-1"), entry(ref, "60", "p2"))
    plan = upload(company, data)
    assert [r["status"] for r in plan["rows"]] == ["matched", "reversal", "partial"]
    upload(company, data, plan["token"])
    assert company.get(f'/api/invoices/{doc["id"]}').json["totals"]["balance"] == "40.00"


def test_stale_preview_and_transactional_rollback(company, monkeypatch):
    c = company
    a, b = invoice(c), invoice(c)
    data = xml(entry(a["payment_reference"]["value"], "50"), entry(b["payment_reference"]["value"], "50", "b2"))
    token = upload(c, data)["token"]
    upload(c, data + b" ", token, expected=409)
    upload(c, data, token + "X", expected=409)
    c.post(f'/api/invoices/{b["id"]}/payments', json={"amount": "10"})
    upload(c, data, token, expected=409)
    assert len(c.get("/api/payments").json) == 1
    token = upload(c, data)["token"]
    from app import reconciliation
    old = reconciliation.register_payment

    def interrupted(doc, *args, **kwargs):
        if doc.id == b["id"]:
            db.session.flush()
            raise ValueError("simulated failure")
        return old(doc, *args, **kwargs)

    monkeypatch.setattr(reconciliation, "register_payment", interrupted)
    upload(c, data, token, expected=422)
    assert len(c.get("/api/payments").json) == 1 and c.get(BASE).json == []
    monkeypatch.setattr(reconciliation, "register_payment", old)
    upload(c, data, token)


def test_ambiguous_references_currency_conflicts_and_false_positives(company):
    c = company
    a = invoice(c)
    b = invoice(c, currency="EUR")
    data = xml(entry(b["payment_reference"]["value"]), entry("RF000001", bank="b2"),
               entry(a["payment_reference"]["value"], bank="b3", day="2099-01-01"))
    assert [r["status"] for r in upload(c, data)["rows"]] == ["currency_mismatch", "unmatched", "future"]
    upload(c, data, choices={0: b["id"]}, expected=422)
    for choices in ({-1: True}, {0: None}, {3: a["id"]}, {1: str(a["id"])}, {0: 0}):
        upload(c, data, choices=choices, expected=422)
    # A pre-existing manual payment on the same date and amount requires review.
    assert c.post(f'/api/invoices/{a["id"]}/payments', json={"amount": "20", "date": "2026-01-13"}).status_code == 200
    assert upload(c, xml(entry(a["payment_reference"]["value"], "20")))["rows"][0]["status"] == "possible_duplicate"
    dup = xml(entry("RF740001", "10"), entry("RF740001", "10"))
    assert [r["status"] for r in upload(c, dup)["rows"]] == ["partial", "duplicate"]


def test_workspace_isolation_role_and_grant_changes(app, company):
    c = company
    doc = invoice(c)
    other = register(app, "other@example.test")
    profile(other)
    other_doc = invoice(other)
    assert doc["payment_reference"] == other_doc["payment_reference"]
    first = upload(c, SAMPLE)
    upload(other, SAMPLE, first["token"], expected=409)
    upload(other, SAMPLE, choices={0: doc["id"]}, expected=422)
    saved = upload(c, SAMPLE, first["token"])
    assert other.get(BASE + "/" + str(saved["id"])).status_code == 404
    assert other.get(BASE).json == []
    assert upload(other, SAMPLE)["rows"][0]["invoice_id"] == other_doc["id"]
    assert c.get(BASE, headers={"X-Joju-Workspace": "99999"}).status_code == 409
    assert app.test_client().get(BASE).status_code == 401
    for role, permissions in (("viewer", None), ("editor", ["invoices"]), ("editor", ["payments"]),
                              ("editor", ["payments", "invoices"])):
        with app.app_context():
            member = Membership.query.order_by(Membership.organization_id.desc()).first()
            member.role, member.permissions = role, permissions
            db.session.commit()
        expected = 200 if permissions and len(permissions) == 2 else 403
        assert other.get(BASE).status_code == expected
        upload(other, SAMPLE, expected=expected)


def test_bank_api_is_separate_authority_and_idempotent(app, company):
    owner = company
    invoice(owner)
    api = app.test_client()
    assert owner.post(KEYS, json={"name": "mixed", "can_issue": True, "can_reconcile": True}).status_code == 422
    normal = headers(new_key(owner, True)[0])
    issued = owner.post(KEYS, json={"name": "bank", "can_reconcile": True}).json
    auth = headers(issued["secret"])
    assert issued["key"]["can_reconcile"] and not issued["key"]["can_issue"]
    assert owner.get(EXTERNAL).status_code == 401
    assert api.get(BASE, headers=auth).status_code == 401
    assert api.get(EXTERNAL, headers=normal).status_code == 403
    assert api.post("/api/v1/invoices", headers=auth, json={}).status_code == 403
    upload(api, SAMPLE, auth=normal, expected=403)
    plan = upload(api, SAMPLE, auth=auth)
    upload(owner, SAMPLE, plan["token"], expected=409)
    posted = upload(api, SAMPLE, plan["token"], auth=auth)
    assert api.get(EXTERNAL, headers=auth).json[0]["id"] == posted["id"]
    assert api.get(EXTERNAL + "/" + str(posted["id"]), headers=auth).json == posted
    owner.delete(KEYS + "/" + str(issued["key"]["id"]))
    assert api.get(EXTERNAL, headers=auth).status_code == 401


def test_concurrent_confirmations_post_only_once(app, company):
    doc = invoice(company, "500")
    auths = [headers(company.post(KEYS, json={"name": name, "can_reconcile": True}).json["secret"])
             for name in ("one", "two")]
    tokens = [upload(app.test_client(), SAMPLE, auth=auth)["token"] for auth in auths]

    def confirm(i):
        r = app.test_client().post(EXTERNAL + "/confirm", data={
            "file": (BytesIO(SAMPLE), "payment.xml"), "token": tokens[i]}, headers=auths[i])
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(confirm, (0, 1))) == [201, 409]
    with app.app_context():
        assert BankImport.query.count() == BankIdentifier.query.count() == Payment.query.count() == 1
    assert company.get(f'/api/invoices/{doc["id"]}').json["totals"]["balance"] == "400.00"


def test_duplicate_after_switch_to_linked_qr_account(company):
    invoice(company, "200")
    upload(company, SAMPLE, upload(company, SAMPLE)["token"])
    assert profile(company, QR, statement_iban=ACCOUNT).status_code == 200
    assert upload(company, SAMPLE)["rows"][0]["status"] == "duplicate"
    reverse = xml(entry("RF740001", bank="R1", reversal=True, original="JOJU-DEMO-PAYMENT-01"))
    plan = upload(company, reverse)
    assert plan["rows"][0]["status"] == "reversal"
    upload(company, reverse, plan["token"])


def test_full_batch_entries_and_duplicate_fallback(company):
    a, b = invoice(company), invoice(company)
    data = xml("""
        <Ntry><Amt Ccy="CHF">125</Amt><CdtDbtInd>CRDT</CdtDbtInd><Sts>BOOK</Sts>
          <BookgDt><Dt>2026-01-13</Dt></BookgDt><AcctSvcrRef>BATCH-1</AcctSvcrRef>
          <NtryDtls><Btch><NbOfTxs>2</NbOfTxs></Btch>""" + "".join(
        f"""<TxDtls><AmtDtls><TxAmt><Amt Ccy="CHF">{amount}</Amt></TxAmt></AmtDtls>
          <RmtInf><Strd><CdtrRefInf><Ref>{d["payment_reference"]["value"]}</Ref>
          </CdtrRefInf></Strd></RmtInf></TxDtls>""" for d, amount in ((a, 100), (b, 25))
    ) + "</NtryDtls></Ntry>").replace(b"001.08", b"001.04")
    plan = upload(company, data)
    assert [r["status"] for r in plan["rows"]] == ["matched", "partial"]
    upload(company, data, plan["token"])
    assert [r["status"] for r in upload(company, data)["rows"]] == ["duplicate", "duplicate"]


def test_ambiguous_scor_never_autoselects_paid_or_open_invoice(app, company):
    from app.models import Invoice
    first, second = invoice(company), invoice(company)
    with app.app_context():
        other = db.session.get(Invoice, second["id"])
        other.options = {**other.options, "payment_reference": first["payment_reference"]}
        db.session.commit()
    preview = upload(company, SAMPLE)
    assert preview["rows"][0]["status"] == "ambiguous" and not preview["rows"][0]["selected"]
    manual = {0: second["id"]}
    approved = upload(company, SAMPLE, choices=manual)
    upload(company, SAMPLE, approved["token"], manual)
    assert company.get("/api/payments").json[0]["invoice_id"] == second["id"]


def test_member_loses_access_between_preview_and_confirmation(app, company):
    invoice(company)
    with app.app_context():
        member = Membership.query.one()
        member.role, member.permissions = "editor", ["invoices", "payments"]
        db.session.commit()
    plan = upload(company, SAMPLE)
    with app.app_context():
        Membership.query.one().permissions = ["invoices"]
        db.session.commit()
    upload(company, SAMPLE, plan["token"], expected=403)
    with app.app_context():
        assert not Payment.query.count()


def test_production_session_csrf_and_bearer_imports(monkeypatch, app):
    import re
    import secrets
    from app import create_app
    from app.services import new_business

    # Exercise production guards with a synthetic user and the fixture's isolated DB.
    monkeypatch.setenv("APP_ENV", "production")
    origin = "https://bank-check.example"
    with app.app_context():
        url = db.engine.url
        password = secrets.token_urlsafe(24)
        new_business("Owner", "Example AG", "owner@bank-check.test", password)
        db.session.commit()
    site = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": url,
        "SQLALCHEMY_ENGINE_OPTIONS": app.config["SQLALCHEMY_ENGINE_OPTIONS"],
        "SECRET_KEY": secrets.token_hex(32), "PUBLIC_URL": origin, "RATELIMIT_STORAGE_URI": "memory://",
        "ADMIN_EMAIL": "", "SMTP_HOST": None, "RENDER_EXTERNAL_HOSTNAME": "", "TRUST_PROXY": False,
    })
    try:
        c = site.test_client()
        html = c.get("/login", base_url=origin).text
        token = re.search('name="csrf_token" value="([^"]+)"', html)[1]
        result = c.post("/login", base_url=origin, headers={"Referer": origin + "/login"},
                        data={"email": "owner@bank-check.test", "password": password, "csrf_token": token})
        assert result.status_code == 302
        html = c.get("/payments", base_url=origin).text
        assert 'id="bank-file"' in html
        csrf = re.search('name="csrf-token" content="([^"]+)"', html)[1]
        h = {"Referer": origin + "/payments", "X-CSRFToken": csrf}
        settings = {"address": "Hofweg 3", "city": "Bern", "country": "CH", "postal_code": "3011",
                    "iban": ACCOUNT, "branding": {"swiss_qr": True}}
        assert c.put("/api/profile", base_url=origin, headers=h, json=settings).status_code == 200
        assert c.post(BASE + "/preview", base_url=origin, data={"file": (BytesIO(SAMPLE), "a.xml")}).status_code == 400
        keys = [c.post(KEYS, base_url=origin, headers=h, json=spec).json["secret"] for spec in (
            {"name": "Supply", "can_issue": True}, {"name": "Reconcile", "can_reconcile": True})]
        external = site.test_client()
        doc = external.post("/api/v1/invoices", base_url=origin, headers=headers(keys[0]), json={
            "customer": {"name": "Example"}, "items": [{"name": "Test", "price": "100", "quantity": "1"}],
            "issue": True, "issue_date": "2026-01-01",
        })
        assert doc.status_code == 201
        assert c.post(BASE + "/preview", base_url=origin, headers=h,
                      data={"file": (BytesIO(SAMPLE), "a.xml")}).json["rows"][0]["selected"]
        review = external.post(EXTERNAL + "/preview", base_url=origin, headers=headers(keys[1]),
                               data={"file": (BytesIO(SAMPLE), "a.xml")})
        assert review.status_code == 200 and "no-store" in review.headers["Cache-Control"]
        confirm = external.post(EXTERNAL + "/confirm", base_url=origin, headers=headers(keys[1]),
                                data={"file": (BytesIO(SAMPLE), "a.xml"), "token": review.json["token"]})
        assert confirm.status_code == 201
        assert c.get("/api/payments", base_url=origin).json[0]["amount"] == "100.00"
    finally:
        with site.app_context():
            db.engine.dispose()


@pytest.mark.parametrize("day", ["2026-01-13", "2026-01-14"])
def test_return_before_credit_and_corrected_manual_reference(company, day):
    a, b = invoice(company), invoice(company)
    other_ref = b["payment_reference"]["value"]
    data = xml(entry(other_ref, bank="return", reversal=True, original="original", day=day),
               entry(other_ref, bank="original"))
    choices = {0: a["id"]}
    plan = upload(company, data, choices=choices)
    assert [r["status"] for r in plan["rows"]] == ["matched", "reversal"]
    upload(company, data, plan["token"], choices)
    assert company.get(f'/api/invoices/{a["id"]}').json["totals"]["balance"] == "100.00"


def test_payments_predating_issue_and_differing_bank_ids_require_review(company):
    a = invoice(company, "500")
    earlier = xml(entry("RF740001", bank="old", day="2025-12-31"))
    row = upload(company, earlier)["rows"][0]
    assert row["status"] == "before_issue" and not row["selected"]
    assignments = {0: a["id"]}
    anonymous = xml(entry(bank="summary"))
    plan = upload(company, anonymous, choices=assignments)
    upload(company, anonymous, plan["token"], assignments)
    assert upload(company, SAMPLE)["rows"][0]["status"] == "possible_duplicate"
