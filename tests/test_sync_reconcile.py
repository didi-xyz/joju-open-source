"""Local connector tests use the production request format with fake provider responses."""

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from app.assistant import Proposal
from app.models import BankImport, Payment
from app.static.api import joju_reconcile as tool
from test_integrations import application, register, KEYS  # noqa: F401
from test_reconciliation import invoice, profile, SAMPLE


def intent(**changes):
    return {
        "id":"pi_test17", "status":"succeeded", "amount_received":10000, "currency":"chf",
        "metadata":{"joju_invoice_number":"0001"}, "livemode":True,
        "latest_charge":{
            "payment_intent":"pi_test17", "livemode":True, "status":"succeeded", "currency":"chf",
            "paid":True, "captured":True, "amount_captured":10000, "disputed":False, "refunded":False,
            "amount_refunded":0, "payment_method_details":{"type":"twint"}, "created":1768347000,
        }, **changes,
    }


@pytest.fixture
def prepared(application, monkeypatch):
    owner = register(application)
    assert profile(owner).status_code == 200
    doc = invoice(owner)
    bank = owner.post(KEYS, json={"can_reconcile":True,"name":"Folder"}).json["secret"]
    assistant = owner.post(KEYS, json={"scope":"assistant","name":"Processor",
                                       "permissions":["payments","payment_drafts","invoices"]}).json["secret"]
    token = "rk_live_fake_for_testing"
    monkeypatch.setenv("JOJU_ASSISTANT_KEY", assistant)
    monkeypatch.setenv("JOJU_BANK_KEY", bank)
    monkeypatch.setenv("STRIPE_READ_KEY", token)
    calls = []
    client = application.test_client()

    class Connector:
        def __init__(self, host, timeout):
            assert host in (tool.STRIPE, tool.JOJU)
            self.host = host

        def request(self, method, path, body, headers):
            calls.append((self.host, method, path))
            if self.host == tool.STRIPE:
                assert method == "GET" and path.startswith("/v1/payment_intents?")
                assert headers["Authorization"] == "Bearer " + token
                assert parse_qs(urlsplit(path).query)["expand[]"] == ["data.latest_charge"]
                self.result = json.dumps({"data":[intent()], "has_more":False}).encode()
                self.status = 200
            else:
                assert headers["Authorization"] == "Bearer " + (bank if "/bank-imports/" in path else assistant)
                response = client.open(path, method=method, data=bytes(body) if body else None, headers=headers)
                self.result = response.data
                self.status = response.status_code

        def getresponse(self):
            return self

        def read(self, size):
            return self.result[:size]

        def close(self):
            pass

    monkeypatch.setattr(tool, "HTTPSConnection", Connector)
    return owner, doc, calls


def test_camt_watcher_and_explicit_single_file_confirmation(application, prepared, tmp_path, monkeypatch, capsys):
    owner, doc, calls = prepared
    file = tmp_path / "daily.xml"
    file.write_bytes(SAMPLE)
    (tmp_path / "unrelated.txt").write_bytes(b"ignore")
    waits = []
    def stop(seconds):
        if len(waits) == 2:
            raise KeyboardInterrupt
        waits.append(seconds)
    monkeypatch.setattr(tool.time, "sleep", stop)
    key = tool._secret("JOJU_BANK_KEY")
    with pytest.raises(KeyboardInterrupt):
        tool.watch(tmp_path, key)
    assert len(calls) == 1 and calls[0][2].endswith("/preview")
    assert "matched" in capsys.readouterr().out
    monkeypatch.setattr(tool.sys, "stdin", SimpleNamespace(isatty=lambda:True))
    monkeypatch.setattr("builtins.input", lambda _: "no")
    tool.check_file(file, key, confirm=True)
    with application.app_context():
        assert not BankImport.query.count() and not Payment.query.count()
    monkeypatch.setattr("builtins.input", lambda _: "POST 1 " + tool.sha256(SAMPLE).hexdigest()[:12])
    tool.check_file(file, key, confirm=True)
    tool.check_file(file, key, confirm=True)
    assert sum(path.endswith("/confirm") for _, _, path in calls) == 1
    with application.app_context():
        assert BankImport.query.count() == Payment.query.count() == 1
    assert owner.get(f"/api/invoices/{doc['id']}").json["status"] == "paid"


def test_stripe_proposals_need_owner_and_replay_safely(application, prepared, capsys):
    owner, doc, calls = prepared
    tool.stripe(7, False)
    assert all(m == "GET" for _, m, _ in calls)
    tool.stripe(7, True)
    tool.stripe(7, True)
    with application.app_context():
        req = Proposal.query.one()
        assert req.payload["method"] == "TWINT via Stripe" and req.payload["amount"] == "100.00"
        assert not Payment.query.count()
        path = f"/automations/requests/{req.id}?workspace={req.organization_id}"
    assert owner.post(path, data={"decision":"approve"}).status_code == 303
    with application.app_context():
        assert Payment.query.one().reference == "pi_test17"
    tool.stripe(7, True)
    assert sum(m == "POST" for _, m, _ in calls) == 2
    output = capsys.readouterr().out
    assert "pending" in output and "rk_live" not in output and "Client AG" not in output


@pytest.mark.parametrize("change", [
    {"status":"failed"}, {"disputed":True}, {"refunded":True}, {"amount_refunded":1},
    {"payment_intent":"pi_other"}, {"paid":False}, {"captured":False},
    {"currency":"eur"}, {"amount_captured":9999},
])
def test_disputed_refunded_or_uncaptured_cannot_match(change):
    event = intent()
    event["latest_charge"].update(change)
    assert tool.match(event, {})[1] is None


def test_strict_metadata_and_pagination(monkeypatch):
    def response(host, path, token):
        if host == tool.STRIPE:
            return {"data":[intent(id="pi2" if "starting_after" in path else "pi_1")],
                    "has_more":"starting_after" not in path}
        page = 2 if "after=1" in path else 1
        return {"items":[{
            "id":page,"version":4,"number":f"{page:04d}", "reference":"duplicate", "state":"issued",
            "filing":"active", "issue_date":"2026-01-01", "currency":"CHF", "totals":{"balance":"100.00"}
        }], "next":1 if page == 1 else None}
    monkeypatch.setattr(tool,"_request",response)
    assert len(list(tool._intents("test",2))) == 2
    idx = tool._invoices("test")
    for bad in ({}, {"joju_order_id":"duplicate"}, {"joju_invoice_number":"1"},
                {"joju_invoice_number":"0001","joju_invoice_id":"2"}):
        assert tool.match(intent(metadata=bad),idx)[1] is None
    assert tool.match(intent(metadata={"joju_invoice_id":"2"}),idx)[1]["data"]["id"] == 2
    idx[("joju_invoice_id","2")][0]["totals"]["balance"] = "99.99"
    assert tool.match(intent(metadata={"joju_invoice_id":"2"}),idx)[1] is None


def test_no_test_intents_for_proposals(monkeypatch):
    monkeypatch.setenv("STRIPE_READ_KEY","rk_test_credentials")
    monkeypatch.setenv("JOJU_ASSISTANT_KEY","fake_credential_here")
    with pytest.raises(tool.CheckError, match="Test payments"):
        tool.stripe(7,True)
    monkeypatch.setenv("STRIPE_READ_KEY","sk_live_credentials")
    with pytest.raises(tool.CheckError, match="restricted"):
        tool.stripe(7,False)
