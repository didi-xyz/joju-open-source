"""Separate document filing from invoice balances, reporting and public delivery."""
from urllib.parse import urlsplit

from app.extensions import db
from app.models import Attachment, AuditEvent, Invoice, InvoiceItem, Membership
from app.projects import TimeEntry
from test_backend import app, draft, issue, register  # noqa: F401
from test_integrations import BODY, INVOICES, headers, new_key
from test_projects import project, entry


def version(c, path):
    return {"version": c.get(path).json["version"]}


def test_archive_and_trash_revoke_links_and_preserve_payment_history(app):
    c = register(app)
    path, original = issue(c)
    doc = c.post(path + "/payments", json={"amount": "50"}).json
    link = urlsplit(c.post(path + "/share").json["url"]).path
    assert c.post(path + "/archive", json={"version": original["version"]}).status_code == 409
    assert c.post(path + "/archive", json=version(c, path)).json["filing"] == "archived"
    assert c.get("/api/invoices").json == []
    archived, = c.get("/api/invoices?filing=archived").json
    assert archived["filing"] == "archived" and archived["totals"]["balance"] == "58.10"
    assert c.get(path).json["active_link"]
    assert c.post(path + "/restore", json=version(c, path)).json["filing"] == "active"
    assert c.delete(path, json=version(c, path)).json["filing"] == "trash"
    assert c.get("/api/invoices").json == []
    assert c.get("/api/invoices?filing=archived").json == []
    trashed, = c.get("/api/invoices?filing=trash").json
    assert trashed["totals"] == archived["totals"] and trashed["status"] == doc["status"]
    assert app.test_client().get(link).status_code == 404
    assert c.post(path + "/share").status_code == 409
    assert c.post(path + "/reminders", json={"version": trashed["version"], "level": 1}).status_code == 409
    assert c.post(path + "/payments", json={"amount": "50"}).status_code == 409
    assert c.delete(path, json=version(c, path)).status_code == 409
    assert c.get("/api/payments").json[0]["amount"] == "50.00"
    assert original["number"] in c.get("/statistics").text
    assert c.post(path + "/restore", json=version(c, path)).json["filing"] == "active"
    assert c.get(path).json["active_link"] is False
    assert c.get("/api/invoices").json[0]["id"] == original["id"]
    assert app.test_client().get(link).status_code == 404
    events = [e["action"] for e in c.get(path).json["history"]]
    assert events[:4] == ["restored", "trashed", "restored", "archived"]


def test_delete_draft_releases_project_time_and_only_its_attachments(app):
    c = register(app)
    p = project(c)
    item = entry(c, p)
    summary = c.get("/api/projects/time", query_string={"project_id": p["id"]}).json
    issued = c.post(f"/api/projects/{p['id']}/invoice", json={
        "rate": "100", "tax": "8.1", "version": p["version"], "timesheet": True,
        "fingerprint": summary["fingerprint"],
    })
    assert issued.status_code == 201
    path = f"/api/invoices/{issued.json['id']}"
    doc = c.get(path).json
    initial = {"version": doc["version"]}
    with app.app_context():
        assert Attachment.query.filter_by(invoice_id=doc["id"]).count() == 1
    assert c.post(path + "/archive", json=version(c, path)).status_code == 200
    assert c.put(path, json={"notes": "changed", **version(c, path)}).status_code == 409
    assert c.post(path + "/issue", json=version(c, path)).status_code == 409
    assert c.get(f"/invoices/{doc['id']}/edit").status_code == 302
    assert c.delete(path, json=initial).status_code == 409
    assert c.delete(path, json=version(c, path)).json["filing"] == "deleted"
    assert c.get(path).status_code == 404
    with app.app_context():
        assert db.session.get(TimeEntry, item["id"]).invoice_id is None
        assert Attachment.query.count() == Invoice.query.count() == InvoiceItem.query.count() == 0
        assert AuditEvent.query.filter_by(action="draft_deleted").count() == 1
    replacement = draft(c)
    assert replacement["id"] != doc["id"] and replacement["number"] != doc["number"]


def test_discard_correction_and_archive_quote_separately(app):
    c = register(app)
    path, original = issue(c)
    copy = c.post(path + "/revise", json={"reason": "Wrong buyer"}).json
    assert c.delete(f"/api/invoices/{copy['id']}", json={"version": copy["version"]}).status_code == 200
    assert c.get(path).json["state"] == "issued"
    assert c.get(path).json["revision_id"] is None
    assert c.post(path + "/revise", json={"reason": "New buyer"}).status_code == 200
    quote = draft(c, kind="quote")
    qpath = f"/api/invoices/{quote['id']}"
    assert c.post(qpath + "/archive", json=version(c, qpath)).status_code == 200
    assert c.get("/api/invoices?kind=quote").json == []
    assert c.get("/api/invoices?filing=archived").json == []
    assert c.get("/api/invoices?kind=quote&filing=archived").json[0]["id"] == quote["id"]
    assert c.get("/api/invoices?filing=unknown").status_code == 422
    assert c.delete(qpath, json=version(c, qpath)).status_code == 200


def test_keep_api_draft_binding_on_delete(app):
    c = register(app)
    h = headers(new_key(c)[0])
    external = app.test_client()
    doc = external.post(INVOICES, headers=h, json=BODY).json
    path = f"/api/invoices/{doc['id']}"
    assert c.delete(path, json=version(c, path)).json["filing"] == "trash"
    assert c.get("/api/invoices").json == []
    assert c.get("/api/invoices?filing=all").json[0]["id"] == doc["id"]
    replay = external.post(INVOICES, headers=h, json=BODY)
    assert replay.status_code == 200 and replay.json["id"] == doc["id"]
    assert c.post(path + "/restore", json=version(c, path)).status_code == 200


def test_draft_delete_will_not_detach_another_tenants_files(app):
    c = register(app)
    doc = draft(c)
    register(app, "other@example.test")
    with app.app_context():
        other = Membership.query.order_by(Membership.user_id.desc()).first()
        # Simulate an inconsistent legacy relation. Deletion must fail closed.
        db.session.add(Attachment(organization_id=other.organization_id, invoice_id=doc["id"],
                                  name="legacy.pdf", mime_type="application/pdf", content=b"original"))
        db.session.commit()
    path = f"/api/invoices/{doc['id']}"
    assert c.get(path).json["attachments"] == []
    assert c.delete(path, json=version(c, path)).status_code == 409
    with app.app_context():
        assert Attachment.query.one().invoice_id == doc["id"]
        assert db.session.get(Invoice, doc["id"]) is not None


def test_filing_workspace_access_and_stale_updates(app):
    c = register(app)
    path, doc = issue(c)
    quote = draft(c, kind="quote")
    qpath = f"/api/invoices/{quote['id']}"
    request = {"version": doc["version"]}
    other = register(app, "other@example.test")
    assert other.post(path + "/archive", json=request).status_code == 404
    assert other.delete(path, json=request).status_code == 404
    assert c.post(path + "/archive?workspace=9999", json=request).status_code == 409
    assert c.delete(path, json={**request, "permanent": True}).status_code == 422
    with app.app_context():
        grant = Membership.query.order_by(Membership.user_id).first()
        grant.role = "viewer"
        db.session.commit()
    assert c.delete(path, json=request).status_code == 403
    assert c.post(path + "/archive", json=request).status_code == 403
    with app.app_context():
        grant = Membership.query.order_by(Membership.user_id).first()
        grant.role, grant.permissions = "editor", ["invoices"]
        db.session.commit()
    assert c.post(qpath + "/archive", json={"version": quote["version"]}).status_code == 403
    assert c.delete(path, json=request).status_code == 403
    assert c.post(path + "/archive", json=request).status_code == 200
    assert c.post(path + "/restore", json=request).status_code == 409
    assert c.post(path + "/restore", json=version(c, path)).status_code == 200
