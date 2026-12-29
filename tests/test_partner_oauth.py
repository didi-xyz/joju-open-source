"""Confidential clients, two distinct workspaces and throwaway OAuth tokens."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest

from app.extensions import db
from app.integrations import ApiKey
from app.partner_oauth import Client, _challenge
from test_backend import app, register  # noqa: F401
from test_workspace_api import permit

URI = "https://store.example.org/oauth/callback"
VERIFY = "v" * 48


def connect(app):
    developer = register(app)
    owner = register(app, "alpine@example.test")
    _, kid = permit(developer)
    _, second = permit(owner)
    with app.app_context():
        oid = db.session.get(ApiKey, kid).organization_id
        target = db.session.get(ApiKey, second).organization_id
    url = f"/settings/developers?workspace={oid}"
    assert (
        developer.post(url, data=dict(name="Unsafe", redirect_uri="http://store.example.org/")).status_code
        == 422
    )
    response = developer.post(url, data=dict(name="Store", redirect_uri=URI))
    assert response.status_code == 200, response.text
    secret = re.search('id="new-secret" readonly value="([^"]+)"', response.text)[1]
    assert secret not in developer.get(url).text
    with app.app_context():
        client_id = Client.query.one().identifier
    assert f'client_id<input readonly value="{client_id}"' in response.text
    auth = (client_id, secret)
    q = dict(
        client_id=client_id,
        redirect_uri=URI,
        scope="get_customers get_products",
        code_challenge=_challenge(VERIFY),
        code_challenge_method="S256",
        response_type="code",
        state="test-1234",
    )
    start = "/api/oauth/authorize"
    for patch in ({"redirect_uri": URI + "/bad"}, {"scope": "workspace"}, {"code_challenge_method": "plain"}):
        assert owner.get(start, query_string=q | patch).status_code == 400
    assert "Sign in" in app.test_client().get(start, query_string=q).text
    consent = owner.get(start, query_string=q)
    assert consent.status_code == 200, consent.text
    assert "GET /customers" in consent.text and "DENY" == consent.headers["X-Frame-Options"]
    proof = re.search('name="proof" value="([^"]+)"', consent.text)[1]
    body = {"proof": proof, "decision": "allow"}
    callback = owner.post(start + f"?workspace={target}", data=body)
    assert callback.status_code == 303, callback.text
    assert owner.post(start + f"?workspace={target}", data=body).status_code == 409
    assert callback.location.startswith(URI + "?")
    params = parse_qs(urlsplit(callback.location).query)
    assert params["state"] == [q["state"]]
    assert params["iss"] == [app.config["PUBLIC_URL"] + "/api"]
    return auth, target, params["code"][0], owner


def tokens(c, auth, code):
    body = dict(grant_type="authorization_code", code=code, redirect_uri=URI, code_verifier=VERIFY)
    assert c.post("/api/oauth/token", data=body, auth=(auth[0], "wrong")).status_code == 401
    assert c.post("/api/oauth/token", data=body | {"code_verifier": "a" * 48}, auth=auth).status_code == 400
    r = c.post("/api/oauth/token", data=body, auth=auth)
    assert r.status_code == 200, r.text
    return r.json


def bearer(token):
    return {"Authorization": "Bearer " + token["access_token"]}


def test_oauth_isolation_and_token_rotation(app):
    app.config["PUBLIC_URL"] = "https://business.example.org"
    auth, oid, code, owner = connect(app)
    c = app.test_client()
    first = tokens(c, auth, code)
    key = bearer(first)
    info = c.get("/api/connection", headers=key)
    assert info.status_code == 200 and info.json["company"]["id"] == oid
    assert info.json["authentication"] == "oauth2"
    assert info.json["permissions"] == ["get_customers", "get_products"]
    owner.post("/api/products", json={"name": "Mine"})
    assert c.get("/api/workspace/v1/products", headers=key).json[0]["name"] == "Mine"
    assert c.post("/api/workspace/v1/products", headers=key, json={"name": "Not allowed"}).status_code == 403
    assert c.get("/api/workspace/v1/payroll", headers=key).status_code == 403
    assert c.get("/api/v1/invoices/1", headers=key).status_code == 403
    form = dict(grant_type="refresh_token", refresh_token=first["refresh_token"])
    second = c.post("/api/oauth/token", data=form, auth=auth)
    assert second.status_code == 200, second.text
    assert c.get("/api/connection", headers=key).status_code == 401
    assert c.get("/api/connection", headers=bearer(second.json)).status_code == 200
    assert c.post("/api/oauth/token", data=form, auth=auth).status_code == 400
    assert c.get("/api/connection", headers=bearer(second.json)).status_code == 401


@pytest.mark.parametrize("origin", ["https://billing.example.org", "https://books.example.org:8443"])
def test_revocation_and_readonly_validation(app, origin):
    app.config["PUBLIC_URL"] = origin
    auth, oid, code, owner = connect(app)
    c = app.test_client()
    token = tokens(c, auth, code)
    assert c.post("/api/oauth/revoke", data={"token": token["access_token"]}, auth=auth).status_code == 200
    assert c.get("/api/connection", headers=bearer(token)).status_code == 401
    h, kid = permit(owner)
    info = c.get("/api/connection", headers=h)
    assert info.json["scope"] == "workspace" and info.json["company"]["id"] == oid
    assert "post_invoices_send" in info.json["permissions"]
    assert info.headers["Cache-Control"] == "private, no-store"
    with app.app_context():
        assert db.session.get(ApiKey, kid).last_used_at is None
    assert owner.get("/api/connection").status_code == 401
    assert c.get("/.well-known/oauth-authorization-server/api").json["issuer"] == origin + "/api"


def test_partner_metadata_and_exchange_require_the_self_hosted_origin(app):
    origin = "https://business.example.org"
    app.config.update(PUBLIC_URL=origin, PRODUCTION=True)
    client = app.test_client()
    path = "/.well-known/oauth-authorization-server/api"
    metadata = client.get(path, base_url=origin).json
    assert metadata["issuer"] == origin + "/api"
    for action, field in [("authorize", "authorization"), ("token", "token"), ("revoke", "revocation")]:
        assert metadata[field + "_endpoint"] == origin + "/api/oauth/" + action
    for configured, supplied in [(origin, "https://billing.example.org"), ("", origin), ("http://local.test", "http://local.test")]:
        app.config["PUBLIC_URL"] = configured
        assert client.get(path, base_url=supplied).status_code == 404
        assert client.post("/api/oauth/token", base_url=supplied).status_code == 404
