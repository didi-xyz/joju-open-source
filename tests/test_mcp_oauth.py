"""OAuth linking uses synthetic keys and un-followed callbacks to the fixed client."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import re
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from authlib.oauth2.rfc7636 import create_s256_code_challenge
import pytest
from werkzeug.serving import make_server

from app.extensions import db
from app.integrations import ApiKey
from app.mcp_oauth import CLIENT, McpGrant, SCOPE, purge_expired
from app.models import Membership, utcnow
from app.public_urls import ORIGIN as ISSUER
from test_assistant import application, grant, register  # noqa: F401


AUTH = "/oauth/authorize"
TOKEN = "/oauth/token"
CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"
VERIFIER = "v" * 72
RESOURCE = ISSUER + "/mcp"
FIXED = dict(client_id=CLIENT, redirect_uri=CALLBACK, resource=RESOURCE)
REQUEST = dict(FIXED, response_type="code", scope=SCOPE, state="unique-state-value",
               code_challenge=create_s256_code_challenge(VERIFIER), code_challenge_method="S256")
METADATA = "/.well-known/oauth-protected-resource/mcp"
MESSAGE = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "joju_permissions", "arguments": {}}}


@pytest.fixture
def owner(application):
    application.config.update(PUBLIC_URL=ISSUER, MCP_REDIRECT_URI=CALLBACK)
    client = register(application)
    grant(client, ["invoices", "payments", "payment_drafts"])
    return client


def form(owner):
    page = owner.get(AUTH, query_string=REQUEST)
    assert page.status_code == 200
    assert "no-store" in page.headers["Cache-Control"]
    assert "script-src 'none'" in page.headers["Content-Security-Policy"]
    assert CALLBACK in page.headers["Content-Security-Policy"]
    assert page.headers["X-Frame-Options"] == "DENY"
    assert b"<script" not in page.data
    body = page.get_data(as_text=True)
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', body))
    assert {"nonce", "csrf_token", "proof", "key"} == set(fields)
    return re.search(r'action="(/oauth/authorize\?workspace=\d+)"', body)[1], fields


def approve(owner):
    path, data = form(owner)
    response = owner.post(path, data=dict(data, decision="allow"))
    assert response.status_code == 303 and response.location.startswith(CALLBACK + "?")
    query = parse_qs(urlsplit(response.location).query)
    assert query["iss"] == [ISSUER] and query["state"] == [REQUEST["state"]]
    return dict(FIXED, grant_type="authorization_code", code=query["code"][0], code_verifier=VERIFIER)


def bearer(client, data):
    result = client.post(TOKEN, data=data)
    assert result.status_code == 200 and result.json["token_type"] == "Bearer"
    assert result.json["scope"] == SCOPE and 0 < result.json["expires_in"] <= 3600
    assert "no-store" in result.headers["Cache-Control"] and "refresh_token" not in result.json
    return {"Authorization": "Bearer " + result.json["access_token"]}


def test_disabled_and_metadata(application):
    application.config["PUBLIC_URL"] = ISSUER
    client = application.test_client()
    for invalid in ("", "http://chatgpt.com/connector/oauth/123", "https://chatgpt.com.other/oauth/abc",
                    CALLBACK + "?redirect_uri=foo", CALLBACK + "/", "https://chatgpt.com/connector/oauth/*"):
        application.config["MCP_REDIRECT_URI"] = invalid
        assert client.get(METADATA).status_code == client.get(AUTH, query_string=REQUEST).status_code == 404
        assert client.post("/mcp", json=MESSAGE).headers["WWW-Authenticate"] == "Bearer"
    application.config["MCP_REDIRECT_URI"] = CALLBACK
    result = client.post("/mcp", json=MESSAGE)
    assert result.status_code == 401 and ISSUER + METADATA in result.headers["WWW-Authenticate"]
    resource = client.get(METADATA).json
    assert resource["resource"] == RESOURCE and resource["authorization_servers"] == [ISSUER]
    issuer = client.get("/.well-known/oauth-authorization-server").json
    assert issuer["code_challenge_methods_supported"] == ["S256"]
    assert issuer["grant_types_supported"] == ["authorization_code"] and "registration_endpoint" not in issuer
    assert client.get(AUTH, query_string=REQUEST).status_code == 200
    assert client.post(AUTH, data={"decision": "allow"}).status_code == 403


def test_mcp_uses_only_the_configured_https_origin(application):
    origin = "https://accounts.example.org:8443"
    client = application.test_client()
    application.config.update(MCP_REDIRECT_URI=CALLBACK, PRODUCTION=True, PUBLIC_URL=origin)
    assert client.get(METADATA, base_url=origin).json["resource"] == origin + "/mcp"
    metadata = client.get("/.well-known/oauth-authorization-server", base_url=origin).json
    assert metadata["issuer"] == origin and metadata["token_endpoint"] == origin + TOKEN
    result = client.post("/mcp", base_url=origin, json=MESSAGE, headers={"Origin": origin})
    assert result.status_code == 401 and origin + METADATA in result.headers["WWW-Authenticate"]
    assert client.post("/mcp", base_url=origin, json=MESSAGE, headers={"Origin": ISSUER}).status_code == 403
    assert client.get(AUTH, base_url=origin, query_string=REQUEST).status_code == 400
    local = dict(REQUEST, resource=origin + "/mcp")
    assert client.get(AUTH, base_url=origin, query_string=local).status_code == 200
    for configured, supplied in [(origin, ISSUER), ("", ISSUER), ("http://local.test", "http://local.test")]:
        application.config["PUBLIC_URL"] = configured
        assert client.get(METADATA, base_url=supplied).status_code == 404
        assert client.post("/mcp", base_url=supplied, json=MESSAGE).status_code == 403


def test_authorization_checks_originated_flow_scope_and_csrf(application, owner):
    application.config["WTF_CSRF_ENABLED"] = True
    for override in (dict(client_id="other"), dict(response_type="token"), dict(resource=RESOURCE + "/other"),
                     dict(redirect_uri=CALLBACK + "?evil"), dict(code_challenge_method="plain"),
                     dict(code_challenge=""), dict(state=""), dict(scope="joju:assistant identity")):
        assert owner.get(AUTH, query_string={**REQUEST, **override}).status_code == 400
    assert owner.get(AUTH, query_string=[*REQUEST.items(), ("state", "again")]).status_code == 400
    path, data = form(owner)
    assert owner.post(path, data=dict(data, decision="allow", csrf_token="")).status_code == 400
    assert owner.post(path, data=dict(data, decision="allow", proof="x")).status_code == 403
    path, data = form(owner)
    assert owner.post(path + "9", data=dict(data, decision="allow")).status_code == 409
    denied = owner.post(path, data=dict(data, decision="deny"))
    assert denied.location.startswith(CALLBACK + "?")
    assert parse_qs(urlsplit(denied.location).query)["error"] == ["access_denied"]
    assert owner.post(path, data=dict(data, decision="allow")).status_code == 400
    with application.app_context():
        assert not McpGrant.query.count()


def test_owner_only_and_never_other_connections(application, owner):
    other = register(application, "other")
    _, other_id = grant(other)
    first = owner.get("/api/settings/keys").json[0]
    path, data = form(owner)
    assert owner.post(path, data=dict(data, decision="allow", key=other_id)).status_code == 403
    path, data = form(owner)
    assert owner.post(f"/api/settings/keys/{first['id']}/rotate", json={"prefix": first["prefix"]}).status_code == 200
    assert owner.post(path, data=dict(data, decision="allow")).status_code == 403
    with application.app_context():
        Membership.query.filter_by(user_id=db.session.get(ApiKey, first["id"]).created_by).one().role = "viewer"
        db.session.commit()
    assert owner.get(AUTH, query_string=REQUEST).status_code == 403


def test_pkce_bound_and_one_use_only(application, owner):
    client = application.test_client()
    application.config["WTF_CSRF_ENABLED"] = True
    data = approve(owner)
    for override in (dict(grant_type="refresh_token"), dict(code_verifier=VERIFIER + "x"),
                     dict(client_id="other"), dict(resource=""), dict(code="x"), dict(client_secret="foo"),
                     dict(redirect_uri="https://chatgpt.com/connector/oauth/123")):
        assert client.post(TOKEN, data={**data, **override}).status_code == 400
    headers = bearer(client, data)
    with application.app_context():
        row = McpGrant.query.one()
        assert row.token_hash and headers["Authorization"].split()[1] not in repr(vars(row))
        assert data["code"] not in repr(vars(row)) and VERIFIER not in repr(vars(row))
    response = client.post("/mcp", json=MESSAGE, headers=headers)
    assert response.status_code == 200 and b"payment_drafts" in response.data and b"receipt_upload" not in response.data
    assert client.get("/api/v1/assistant", headers=headers).status_code == 401
    assert client.post(TOKEN, data=data).status_code == 400
    assert client.post("/mcp", json=MESSAGE, headers=headers).status_code == 401


def test_only_one_concurrent_exchange_succeeds(application, owner):
    data = approve(owner)

    def exchange(_):
        return application.test_client().post(TOKEN, data=data).status_code

    with ThreadPoolExecutor(2) as workers:
        assert sorted(workers.map(exchange, (1, 2))) == [200, 400]


def test_mobile_consent_and_intercepted_callback(application, owner, page):
    # Real CSRF form and redirect in Chrome. Intercept every outside request
    # locally before the browser could send an authorization code off-device.
    application.config["WTF_CSRF_ENABLED"] = True
    server = make_server("127.0.0.1", 0, application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        site = f"http://127.0.0.1:{server.server_port}"
        name = application.config["SESSION_COOKIE_NAME"]
        page.context.add_cookies([{"name": name, "value": owner.get_cookie(name).value, "url": site}])

        def local_only(route):
            if route.request.url.startswith(site + "/"):
                route.continue_()
            elif route.request.url.startswith(CALLBACK + "?"):
                route.fulfill(body="Simulated redirect", status=200)
            else:
                route.abort()

        page.route("**/*", local_only)
        page.set_viewport_size({"width": 320, "height": 740})
        page.goto(site + AUTH + "?" + urlencode(REQUEST))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("button[value=allow]").click()
        page.wait_for_url(CALLBACK + "?**", timeout=6000)
        assert parse_qs(urlsplit(page.url).query)["code"][0].startswith("jc_")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("revoke", ["pause", "rotate", "revoke", "expire", "redirect", "issuer"])
def test_connection_invalidation(application, owner, revoke):
    client = application.test_client()
    headers = bearer(client, approve(owner))
    data = approve(owner)
    original = owner.get("/api/settings/keys").json[0]
    path = f"/api/settings/keys/{original['id']}"
    if revoke == "pause":
        with owner.session_transaction() as state:
            url = "/automations/rules?workspace=" + str(state["organization_id"])
        for version, action in enumerate(("pause", "resume")):
            assert owner.post(url, data={"version": version, "action": action}).status_code == 303
    elif revoke == "rotate":
        assert owner.post(path + "/rotate", json={"prefix": original["prefix"]}).status_code == 200
    elif revoke == "revoke":
        assert owner.delete(path).status_code == 200
    elif revoke == "expire":
        with application.app_context():
            McpGrant.query.update({"expires_at": utcnow() - timedelta(seconds=1)})
            db.session.commit()
            assert purge_expired() == 2
            db.session.commit()
    elif revoke == "issuer":
        application.config["PUBLIC_URL"] = "https://new.example.org"
        data["resource"] = "https://new.example.org/mcp"
    else:
        application.config["MCP_REDIRECT_URI"] = data["redirect_uri"] = "https://chatgpt.com/connector/oauth/demo-id"
    assert client.post("/mcp", json=MESSAGE, headers=headers).status_code == 401
    assert client.post(TOKEN, data=data).status_code == 400
