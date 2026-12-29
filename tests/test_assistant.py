"""No external credentials, network calls or real workspace data."""

from datetime import timedelta

import pytest

from app.assistant import Proposal
from app.extensions import db
from app.models import Invoice, InvoiceSequence, utcnow
from test_integrations import BODY, INVOICES, KEYS, application, headers, new_key, register  # noqa: F401

ROOT = "/api/v1/assistant"
PENDING = ROOT + "/requests"
PREVIEW = ROOT + "/preview"
LIST = ROOT + "/records/"
ALL = [
    "invoices",
    "customers",
    "products",
    "quotes",
    "projects",
    "receipts",
    "expenses",
    "payments",
    "invoice_drafts",
    "quote_drafts",
    "customer_drafts",
    "product_drafts",
    "reminder_drafts",
]


def grant(owner, rights=ALL, **limits):
    r = owner.post(KEYS, json={"scope": "assistant", "permissions": rights, "name": "My workflow", **limits})
    assert r.status_code == 201, r.json
    return headers(r.json["secret"]), r.json["key"]["id"]


def decide(owner, item, decision="approve"):
    with owner.session_transaction() as s:
        oid = s["organization_id"]
    return owner.post(f"/automations/requests/{item}?workspace={oid}", data={"decision": decision})


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("invoice", BODY),
        ("quote", BODY),
        ("customer", BODY["customer"]),
        ("product", {"name": "My time", "price": "42.50", "unit": "h"}),
    ],
)
def test_human_decision_and_replay(application, action, data):
    owner = register(application)
    client = application.test_client()
    key, _ = grant(owner)
    body = {"action": action, "data": data}
    preview = client.post(PREVIEW, json=body, headers=key)
    assert preview.status_code == 200 and not preview.json["saved"], preview.json
    assert "business" not in preview.json["preview"]
    r = client.post(PENDING, json=body, headers=key)
    assert r.status_code == 201, r.json
    assert client.post(PENDING, json=body, headers=key).json == r.json
    assert client.post(PENDING, json={**body, "data": {}}, headers=key).status_code == 409
    with application.app_context():
        assert not Invoice.query.count() and not any(s.value for s in InvoiceSequence.query.all())
    assert client.get(LIST + action + "s", headers=key).json["items"] == []
    request_id = r.json["id"]
    assert decide(owner, request_id).status_code == 303
    assert decide(owner, request_id).status_code == 409
    approved = client.get(PENDING + f"/{request_id}", headers=key).json
    assert approved["state"] == "approved" and approved["result_id"]
    assert client.post(PENDING, json=body, headers=key).json == approved
    (row,) = client.get(LIST + action + "s", headers=key).json["items"]
    assert row["id"] == approved["result_id"]
    if action in ("invoice", "quote"):
        assert row["state"] == "draft" and row["totals"]["total"] == "259.44"
    with application.app_context():
        assert Proposal.query.one().payload is None


def test_read_filters_and_reminder_stale(application):
    owner = register(application)
    key, _ = grant(owner)
    secret, _ = new_key(owner, True)
    issued = owner.post(INVOICES, headers=headers(secret), json={**BODY, "issue": True}).json
    for path in (
        "customers",
        "products",
        "projects",
        "time?unbilled=true",
        "receipts",
        "expenses",
        "payments",
    ):
        assert owner.get(LIST + path, headers=key).status_code == 200
    (row,) = owner.get(LIST + "invoices?status=overdue&currency=CHF&q=Alpine", headers=key).json["items"]
    assert row["id"] == issued["id"] and "business" not in row and "email" not in row["customer"]
    assert owner.get(LIST + "invoices?status=paid", headers=key).json["items"] == []
    assert owner.get(LIST + "invoices?status=paid&status=overdue", headers=key).status_code == 422
    body = {"action": "reminder", "data": {"id": row["id"], "version": row["version"]}}
    assert owner.post(PREVIEW, headers=key, json=body).json["preview"]["fee"] == "0"
    queued = owner.post(PENDING, headers=key, json=body).json
    paid = owner.post(
        f"/api/invoices/{row['id']}/payments",
        json={"amount": "259.44", "version": row["version"], "method": "Cash"},
    )
    assert paid.status_code == 200, paid.json
    assert decide(owner, queued["id"]).status_code == 409
    assert owner.get(LIST + "invoices?status=overdue", headers=key).json["items"] == []
    (payment,) = owner.get(LIST + "payments", headers=key).json["items"]
    assert payment["amount"] == "259.44"
    assert decide(owner, queued["id"], "reject").status_code == 303


def test_workspace_grants_and_limits(application):
    owner, other = register(application), register(application, "different")
    auth, key_id = grant(owner, ["invoice_drafts"], max_amount="300", limit_currency="CHF")
    other_auth, _ = grant(other)
    assert other.get(ROOT, headers=auth).json["permissions"] == ["invoice_drafts"]
    assert owner.get(LIST + "invoices", headers=auth).status_code == 403
    assert owner.get(LIST + "payroll", headers=auth).status_code == 404
    assert owner.post(INVOICES, json=BODY, headers=auth).status_code == 403
    body = {"action": "invoice", "data": BODY}
    assert owner.post(PENDING, json={**body, "action": "quote"}, headers=auth).status_code == 403
    for changes, code in [
        ({"issue": True}, 422),
        ({"customer_id": 1}, 403),
        ({"currency": "EUR"}, 403),
        ({"items": [{"price": "301", "name": "Test"}]}, 403),
    ]:
        assert (
            other.post(PREVIEW, json={**body, "data": {**BODY, **changes}}, headers=auth).status_code == code
        )
    item = other.post(PENDING, json=body, headers=auth).json["id"]
    assert decide(other, item).status_code == 404
    assert other.get(PENDING + f"/{item}", headers=other_auth).status_code == 404
    assert owner.delete(f"{KEYS}/{key_id}").status_code == 200
    assert decide(owner, item).status_code == 409
    assert decide(owner, item, "reject").status_code == 303
    with application.app_context():
        assert not Invoice.query.count()


def test_expired_request(application):
    owner = register(application)
    key, _ = grant(owner)
    item = owner.post(PENDING, json={"action": "invoice", "data": BODY}, headers=key).json["id"]
    with application.app_context():
        Proposal.query.one().created_at = utcnow() - timedelta(days=15)
        db.session.commit()
    assert owner.get(PENDING + f"/{item}", headers=key).json["state"] == "expired"
    assert decide(owner, item).status_code == 409
