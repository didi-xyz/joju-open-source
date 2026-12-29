"""Account exports must never follow the active workspace into another company."""

from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import PurePosixPath
from zipfile import ZipFile

from flask import session
from flask_login import login_user
from pypdf import PdfReader
import pytest
from werkzeug.exceptions import Forbidden

from app import demo
from app.delivery import Mailbox
from app.extensions import db
from app.integrations import ApiKey
from app.invitations import BookkeeperInvitation
from app.models import (
    Attachment, AuditEvent, Customer, Invoice, Membership, OIDCIdentity, Organization, PublicLink,
    Receipt, User, utcnow,
)
from app.payroll import GeneratedPayslip, Payslip
from app.portability import _RECORDS, export_account
from test_backend import app, draft, issue, register  # noqa: F401
from test_quote_acceptance import link, signature
from test_quote_workflow import issue_quote

URL = "/account/export"


def ids(client):
    with client.session_transaction() as browser:
        return int(browser["_user_id"]), browser["organization_id"]


def archive(client):
    response = client.post(URL)
    assert response.status_code == 200 and response.mimetype == "application/zip"
    assert response.is_streamed and response.cache_control.no_store
    assert response.headers["Content-Disposition"].startswith('attachment; filename="Joju-')
    with response:
        data = response.data
    bundle = ZipFile(BytesIO(data))
    assert not bundle.testzip()
    assert len(bundle.namelist()) == len(set(bundle.namelist()))
    for name in bundle.namelist():
        assert not PurePosixPath(name).is_absolute() and ".." not in PurePosixPath(name).parts
        assert "\\" not in name
    return bundle, json.loads(bundle.read("manifest.json"))["companies"]


def test_all_business_tables_are_accounted_for(app):
    # New company records need an explicit decision on fields and attachments.
    models = {t.name for t in db.metadata.tables.values() if "organization_id" in t.c}
    assert {name for section in _RECORDS.values() for name in section} == models - {"demo_sessions"}


def test_full_archive_includes_pdf_history_originals_and_tables(app, monkeypatch):
    owner = register(app)
    uid, oid = ids(owner)
    monkeypatch.setattr(demo, "business_today", lambda: date(2026, 5, 15))
    with app.test_request_context("/"):
        login_user(db.session.get(User, uid))
        session["organization_id"] = oid
        demo._sample_data(oid, uid, "de")
        slip = Payslip.query.one()
        db.session.add(GeneratedPayslip(organization_id=oid, employee_id=slip.employee_id, created_by=uid,
                                        period_end=slip.period_end, snapshot=slip.snapshot, fingerprint="f" * 64))
        receipt = Receipt.query.one()
        receipt.archived = True
        receipt.merchant = "../../Papeterie"
        doc = Invoice.query.filter_by(number="0001", kind="invoice").one()
        original = receipt.content
        doc_id = doc.id
        db.session.add(Attachment(organization_id=oid, invoice_id=doc.id, name="../contract.png",
                                  mime_type="image/png", content=original))
        db.session.get(Organization, oid).name = "..\\..\\Alp Studio"
        db.session.commit()
    path = f"/api/invoices/{doc_id}"
    response = owner.post(path + "/reminders", json={"version": owner.get(path).json["version"], "level": 1})
    assert response.status_code == 201
    assert owner.post(path + "/archive", json={"version": owner.get(path).json["version"]}).status_code == 200
    bundle, (company,) = archive(owner)
    names = bundle.namelist()
    assert company["pdf_unavailable"] == [] and company["pdfs"] == 10
    assert company["originals"] == 2
    for marker in ("Expenses/Receipts/2026/05", "Sales/Attachments"):
        name, = [n for n in names if marker in n]
        assert bundle.read(name) == original
    for marker in ("Sales/Invoices/", "Sales/Reminders/", "Sales/Quotes/", "Payments/Receipts/",
                   "Payroll/2026/04/Recorded/", "Payroll/2026/04/Generated/"):
        pdf = next(n for n in names if marker in n)
        assert bundle.read(pdf).startswith(b"%PDF")
    invoices = json.loads(bundle.read(company["folder"] + "Sales/invoices.json"))
    assert {row["filing"] for row in invoices} == {"active", "archived"}
    assert any(row["state"] == "draft" for row in invoices)
    assert company["records"]["time_entries"] == company["records"]["expenses"] == 1
    assert company["records"]["customers"] == 3
    assert company["records"]["invoice_items"] == 6
    invoice_csv = bundle.read(company["folder"] + "Sales/invoices.csv")
    assert b"customer_name,outstanding" in invoice_csv and b"branding" not in invoice_csv
    payroll_csv = bundle.read(company["folder"] + "Payroll/payslips.csv")
    assert b"Anna Muster" in payroll_csv and b"gross,deducted,net,reimbursement,payout" in payroll_csv
    assert b"snapshot" not in payroll_csv
    assert b"invoice_number,currency" in bundle.read(company["folder"] + "Payments/payments.csv")
    assert company["folder"] + "Automations/api_keys.json" not in names
    assert owner.get(path).status_code == 200


def test_invited_admin_and_credential_isolation(app):
    owner = register(app)
    uid, oid = ids(owner)
    colleague = register(app, "second@work.test")
    fellow_id, invited = ids(colleague)
    issued, _ = issue(colleague)
    my_draft = draft(owner)
    marker = "X" * 60
    with app.app_context():
        db.session.get(User, uid).password_hash = marker
        db.session.add_all([
            Membership(organization_id=invited, user_id=uid, role="owner"),
            BookkeeperInvitation(organization_id=invited, created_by=fellow_id, accepted_by=uid, role="owner",
                                 email="owner@work.test", token_hash=marker, accepted_at=utcnow(),
                                 expires_at=utcnow() + timedelta(days=3)),
            Mailbox(organization_id=oid, address="me@work.test", host="mail.test", port=465, credential=marker),
            ApiKey(organization_id=oid, created_by=uid, name="API client", prefix="demo", token_hash=marker),
            OIDCIdentity(user_id=uid, provider="google", issuer="accounts.example", subject=marker),
            AuditEvent(organization_id=oid, action="payment", details={"detail": "CHF 10", "body_hash": marker}),
            PublicLink(organization_id=oid, invoice_id=my_draft["id"], token_hash=marker, expires_at=utcnow()),
        ])
        db.session.commit()
        invite_id = BookkeeperInvitation.query.one().id
    with owner.session_transaction() as browser:
        browser["organization_id"] = invited
        browser["invitation_id"] = invite_id
    assert owner.get(issued).status_code == 200
    bundle, (company,) = archive(owner)
    assert company["id"] == oid and company["records"]["invoices"] == 1
    account = json.loads(bundle.read("Account/profile.json"))
    assert account["login_providers"] == ["google"] and len(account["memberships"]) == 2
    all_data = b"".join(bundle.read(n) for n in bundle.namelist())
    assert marker.encode() not in all_data and b"alex@example.test" not in all_data
    assert b"API client" in all_data and b"CHF 10" in all_data
    assert ids(owner) == (uid, invited)
    with app.test_request_context(URL):
        login_user(db.session.get(User, uid))
        with pytest.raises(Forbidden):
            export_account(uid, [oid, invited])
        with pytest.raises(Forbidden):
            export_account(fellow_id, [invited])


def test_signed_offer_and_original_preserve_evidence(app):
    owner = register(app)
    path, _ = issue_quote(owner)
    guest = app.test_client()
    token = link(owner, path)
    form = signature(guest, token)
    assert guest.post("/shared/quote/sign", data=form).status_code == 200
    bundle, (company,) = archive(owner)
    assert not company["pdf_unavailable"]
    archived = bundle.read(next(name for name in bundle.namelist() if "/Originals/" in name))
    assert sha256(archived).hexdigest() == form["digest"]
    signed = bundle.read(next(name for name in bundle.namelist() if "/Signed/" in name))
    evidence = PdfReader(BytesIO(signed)).pages[-1].extract_text()
    assert form["name"] in evidence and form["digest"] in evidence


def test_matching_document_numbers_in_two_companies_remain_separate(app):
    owner = register(app)
    peer = register(app, "other@work.test")
    uid, first = ids(owner)
    _, second = ids(peer)
    issue(owner)
    issue(peer)
    with app.app_context():
        db.session.add(Membership(organization_id=second, user_id=uid, role="owner"))
        for oid in (first, second):
            invoice = Invoice.query.filter_by(organization_id=oid).one()
            invoice.customer = {**invoice.customer, "name": f"Buyer {oid}"}
        db.session.commit()
    bundle, companies = archive(owner)
    assert {c["id"] for c in companies} == {first, second}
    for company in companies:
        pdf, = [n for n in bundle.namelist() if n.startswith(company["folder"]) and n.endswith(".pdf")]
        text = PdfReader(BytesIO(bundle.read(pdf))).pages[0].extract_text()
        assert f'Buyer {company["id"]}' in text
    assert ids(owner) == (uid, first)


def test_unavailable_derived_pdf_never_drops_the_record(app, monkeypatch):
    owner = register(app)
    issue(owner)

    def broken(doc):
        raise ValueError("Internal error with private data")

    monkeypatch.setattr("app.rendering.render_invoice_pdf", broken)
    with app.app_context():
        Customer.query.one().name = "  =2+2"
        db.session.commit()
    bundle, (company,) = archive(owner)
    assert company["records"]["invoices"] == 1
    assert len(company["pdf_unavailable"]) == 1
    assert b"private data" not in bundle.read("manifest.json")
    assert b"'  =2+2" in bundle.read(company["folder"] + "Directory/customers.csv")
    assert b'"  =2+2"' in bundle.read(company["folder"] + "Directory/customers.json")


def test_nonfounder_only_gets_their_profile_and_interrupted_download_can_restart(app):
    owner = register(app)
    issue(owner)
    with app.app_context():
        Membership.query.one().role = "editor"
        db.session.commit()
    with owner.post(URL, buffered=False) as response:
        assert response.status_code == 200 and response.is_streamed
    bundle, companies = archive(owner)
    assert companies == []
    assert set(bundle.namelist()) == {"README.txt", "Account/profile.json", "manifest.json"}
    assert owner.post(URL, headers={"Authorization": "Bearer not-a-user"}).status_code == 403
    assert app.test_client().post(URL).status_code == 302
