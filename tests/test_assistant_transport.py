"""Exercise the same approval boundaries over HTTP and MCP."""

import json
from datetime import timedelta
from app.i18n import business_today
from app.models import Invoice
from app.static.api.joju_mcp import Server
from test_assistant import grant, decide, LIST, PENDING, PREVIEW
from test_integrations import BODY, INVOICES, application, headers, new_key, register  # noqa: F401


def rpc(client, auth, method, params=None):
    msg = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", headers=auth, json=msg)


def test_no_guest_or_browser_fallback(application):
    client = register(application)
    assert rpc(client, {}, "tools/list").status_code == 401
    assert rpc(client, headers(new_key(client)[0]), "tools/list").status_code == 403
    auth, _ = grant(client, ["invoices"])
    assert rpc(client, {**auth, "Origin": "https://other.test"}, "tools/list").status_code == 403
    assert (
        rpc(
            client, {**auth, "Authorization": "Bearer joju_" + "0" * 10 + "_" + "0" * 43}, "tools/list"
        ).status_code
        == 401
    )
    assert client.get("/mcp").status_code == 405
    assert rpc(client, auth, "initialize").json["result"]["capabilities"]["tools"]
    assert (
        client.post(
            "/mcp", headers=auth, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        ).status_code
        == 202
    )
    tools = rpc(client, auth, "tools/list").json["result"]["tools"]
    assert len(tools) == 5
    result = rpc(client, auth, "tools/call", {"name": "joju_search", "arguments": {"resource": "customers"}})
    assert result.json["result"]["isError"]
    assert result.json["id"] == 1


def test_mcp_round_trip(application):
    owner = register(application)
    auth, _ = grant(owner, ["invoices", "invoice_drafts"])
    other = application.test_client()

    def call(name, **kwargs):
        result = rpc(other, auth, "tools/call", {"name": "joju_" + name, "arguments": kwargs}).json["result"]
        assert not result["isError"], result
        return json.loads(result["content"][0]["text"])

    assert call("permissions")["review_required"]
    args = {"action": "invoice", "data": BODY}
    assert not call("preview", **args)["saved"]
    proposal = call("propose", request_id="order-55", **args)
    assert proposal == call("propose", request_id="order-55", **args)
    assert call("search", resource="invoices")["items"] == []
    page = owner.get("/automations")
    assert page.status_code == 200 and b"Alpine AG" in page.data
    assert decide(owner, proposal["id"]).status_code == 303
    assert call("status", id=proposal["id"])["state"] == "approved"
    assert len(call("search", resource="invoices", q="Alp", limit=1)["items"]) == 1


def test_local_tool_never_sends_arbitrary_paths():
    calls = []
    server = Server(lambda *args: calls.append(args))

    def request(method, **params):
        return server.handle({"jsonrpc": "2.0", "id": 12, "method": method, "params": params})

    assert request("tools/list")["error"]
    request("initialize", protocolVersion="2025-11-25")
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    for name, args in (
        ("joju_search", {"resource": "../admin"}),
        ("joju_status", {"id": "1?query=true"}),
        ("joju_propose", {"action": "invoice", "request_id": "a\nb", "data": {}}),
    ):
        assert request("tools/call", name=name, arguments=args)["result"]["isError"]
    assert not calls
    request("tools/call", name="joju_search", arguments={"resource": "time", "unbilled": True})
    assert calls == [("/records/time?unbilled=true",)]


def test_payment_proposal_is_not_a_payment(application):
    owner = register(application)
    auth, _ = grant(owner, ["invoices", "payments", "payment_drafts"])
    invoice = owner.post(
        INVOICES, json={**BODY, "issue": True}, headers=headers(new_key(owner, True)[0])
    ).json
    data = {
        "id": invoice["id"],
        "version": invoice["version"],
        "reference": "import-55",
        "amount": "150",
        "currency": "CHF",
        "date": business_today().isoformat(),
        "method": "Card",
    }
    body = {"action": "payment", "data": data}
    for bad in (
        {"currency": "EUR"},
        {"amount": "300"},
        {"amount": "0"},
        {"date": (business_today() + timedelta(days=1)).isoformat()},
    ):
        assert owner.post(PREVIEW, headers=auth, json={**body, "data": {**data, **bad}}).status_code == 422
    item = owner.post(PENDING, headers=auth, json=body).json
    assert owner.get(LIST + "payments", headers=auth).json["items"] == []
    assert decide(owner, item["id"]).status_code == 303
    assert decide(owner, item["id"]).status_code == 409
    current = owner.get(LIST + "invoices?status=partial", headers=auth).json["items"][0]
    assert current["totals"]["balance"] == "109.44"
    data.update(version=current["version"], amount="10")
    assert owner.post(PREVIEW, headers=auth, json=body).status_code == 409
    with application.app_context():
        assert Invoice.query.count() == 1
