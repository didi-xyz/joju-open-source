"""Run the public workspace contract with two separate companies and disposable keys."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.workspace_api import PREFIX as API
from test_backend import app, register  # noqa: F401
from test_workspace_api import permit
from test_api_permissions import custom


def setup(app):
    owner = register(app)
    auth, _ = permit(owner)
    auth.pop("Idempotency-Key", None)
    return app.test_client(), owner, auth


def test_default_product_price_and_overrides(app):
    c, owner, headers = setup(app)
    owner.post("/api/tax-rates", json={"name": "VAT", "rate": "8.1"})
    item = dict(name="Design", price="120", unit="h", description="Design consultation")
    product = c.post(API + "/products", headers=headers, json=item).json
    pid = product["id"]
    fixed = c.post(
        API + "/products", headers=headers, json=item | {"taxes": [{"name": "Local", "rate": "2"}]}
    ).json
    url = API + "/invoices"
    created = c.post(
        url,
        headers=headers,
        json={
            "client_id": "sale-1001",
            "customer": {"name": "Store"},
            "items": [
                {"product_id": pid, "quantity": 2},
                {
                    "product_id": pid,
                    "name": "Complimentary",
                    "unit": "day",
                    "description": "",
                    "price": 0,
                    "tax": 0,
                },
                {"product_id": fixed["id"]},
                {"product_id": pid, "taxes": [], "price": "10"},
                {"name": "Manual", "price": "1", "tax": 0},
            ],
        },
    )
    assert created.status_code == 201, created.text
    doc = created.json
    rows = doc["items"]
    assert item.items() <= rows[0].items()
    assert [row["tax"] for row in rows] == ["8.1", "0", "2", "0", "0"]
    assert {k: rows[1][k] for k in item} == dict(name="Complimentary", description="", unit="day", price="0")
    assert doc["totals"]["total"] == "392.84"
    assert c.put(API + f"/products/{pid}", headers=headers, json={"price": "10", "tax": "0"}).status_code == 200
    url += "/" + str(doc["id"])
    saved = c.put(url, headers=headers, json={"version": doc["version"], "notes": "Test"}).json
    issued = c.post(url + "/issue", headers=headers, json={"version": saved["version"]})
    assert issued.status_code == 200, issued.text
    assert issued.json["items"] == rows
    assert issued.json["totals"]["total"] == "392.84"
    second = register(app, "another@sample.test")
    alt, _ = permit(second)
    assert (
        c.post(
            API + "/invoices", headers=alt, json={"client_id": "sale-1002", "items": [{"product_id": pid}]}
        ).status_code
        == 404
    )


@pytest.mark.parametrize("resource", ["products", "customers"])
def test_transactional_directory_and_sync(app, resource):
    c, owner, auth = setup(app)
    root = API + "/" + resource
    first = dict(name="Original", external_id="a1")
    second = dict(name="Other", external_id="b2")
    if resource == "products":
        first.update(sku="DESIGN", price="12.50")
        second.update(sku="ABC")
    imported = c.post(root + "/bulk", json={"items": [first, second]}, headers=auth)
    assert imported.status_code == 200, imported.text
    a, b = imported.json
    assert a["id"] != b["id"]
    assert c.post(root, json=first, headers=auth).status_code == 409
    if resource == "products":
        assert (
            c.post(root + "/upsert", json={"external_id": "a1", "sku": "ABC"}, headers=auth).status_code == 409
        )
        assert c.get(root + "?sku=DESIGN", headers=auth).json == [a]
    assert (
        c.post(root + "/bulk", json={"items": [first | {"name": "Changed"}, first]}, headers=auth).status_code
        == 409
    )
    assert c.get(root + "?external_id=a1", headers=auth).json == [a]
    assert (
        c.post(root + "/bulk", json={"items": [first | {"name": "Changed"}, {}]}, headers=auth).status_code
        == 422
    )
    assert c.get(root + "?search=Original", headers=auth).json == [a]
    patch = {"name": "Renamed", "external_id": "a1"}
    r = c.post(root + "/upsert", headers=auth, json=patch)
    assert r.json["id"] == a["id"]
    page = c.get(
        root, headers=auth, query_string={"limit": 1, "sort": "-updated_at", "updated_since": a["updated_at"]}
    )
    assert page.headers["X-Total-Count"] == "2" and page.headers["X-Next-Offset"] == "1"
    assert page.json == [r.json]
    assert c.get(root + "?limit=1&offset=1&sort=-updated_at", headers=auth).json == [b]
    assert c.get(root + "?updated_since=2026-01-01", headers=auth).status_code == 422
    assert c.delete(root + "/" + str(b["id"]), headers=auth).status_code == 200
    assert c.post(root + "/upsert", json=second, headers=auth).status_code == 409
    assert len(c.get(root + "?filing=all", headers=auth).json) == 2
    other = register(app, "someone@sample.test")
    auth2, _ = permit(other)
    assert c.post(root, headers=auth2, json=first).status_code == 201
    limited, _ = custom(owner, "get_" + resource)
    assert c.post(root + "/bulk", headers=limited, json={"items": [first]}).status_code == 403


def test_duplicate_create_and_structured_error(app):
    c, _, auth = setup(app)
    path = API + "/customers"
    h = {**auth, "Idempotency-Key": "same-erp-job"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(lambda _: app.test_client().post(path, headers=h, json={"name": "A"}), range(3))
        )
    assert sorted(r.status_code for r in results) == [200, 200, 201]
    assert len({r.json["id"] for r in results}) == 1
    err = c.post(path, headers=h, json={"name": "B"})
    assert err.status_code == 409
    assert err.json["code"] == "conflict" and err.json["error"]
    assert err.headers["X-Request-ID"] == err.json["request_id"]
    assert len(c.get(path, headers=h).json) == 1
    for path in ["/invoices?limit=1", "/payments?sort=updated_at&limit=10"]:
        assert c.get(API + path, headers=auth).status_code == 200
