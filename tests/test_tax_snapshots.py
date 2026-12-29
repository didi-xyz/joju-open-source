"""Named taxes stay attached to catalogue overrides, invoice lines and API output."""

from io import BytesIO

import pytest
from pypdf import PdfReader

from test_backend import app, draft, register  # noqa: F401
from test_integrations import BODY, INVOICES, headers, new_key

VAT = {"name": "MWST", "rate": "8.1"}
LOCAL = {"name": "Local levy", "rate": "2"}
SALE = {"name": "Sales tax", "rate": "2"}


def defaults(c):
    ids = [c.post("/api/tax-rates", json=rate).json["id"] for rate in (VAT, LOCAL, SALE)]
    result = c.put("/api/tax-rates", json={"default_ids": ids})
    assert result.status_code == 200, result.text
    assert all(row["is_default"] for row in result.json)
    return ids


def test_product_inheritance_line_overrides_and_immutable_tax_history(app):
    c = register(app)
    ids = defaults(c)
    dynamic = c.post("/api/products", json={"name": "Labour", "price": "100"}).json
    fixed = c.post("/api/products", json={"name": "Supplies", "price": "100", "taxes": [LOCAL, SALE]}).json
    assert dynamic["inherit_tax"] and dynamic["tax"] == "12.1"
    assert fixed["tax"] == "4" and not fixed["inherit_tax"]
    product = f'/api/products/{fixed["id"]}'
    assert c.put(product, json={"name": "Paper"}).json["taxes"] == [LOCAL, SALE]
    doc = draft(c)
    path = f'/api/invoices/{doc["id"]}'
    items = [
        {"name": "Labour", "price": "100", "product_id": dynamic["id"]},
        {"name": "Paper", "price": "100", "product_id": fixed["id"]},
        {"name": "Exempt", "price": "100", "taxes": []},
    ]
    body = {"version": doc["version"], "customer": {"name": "Example AG"}, "items": items}
    saved = c.put(path, json=body).json
    assert saved["totals"]["total"] == "316.10"
    assert [item["tax"] for item in saved["items"]] == ["12.1", "4", "0"]
    assert c.post("/api/preview", json=saved).json["totals"] == saved["totals"]
    c.delete(f"/api/tax-rates/{ids[0]}")
    assert c.get(f'/api/products/{dynamic["id"]}').json["tax"] == "4"
    assert c.put(product, json={"tax": "0"}).json["taxes"] == []
    assert c.put(product, json={"tax": None}).json["inherit_tax"]
    issued = c.post(path + "/issue", json={"version": saved["version"]}).json
    assert issued["totals"] == saved["totals"]
    dup = c.post(path + "/duplicate", json={"kind": "quote"}).json
    assert dup["totals"] == issued["totals"] and dup["items"] == issued["items"]
    content = c.get(path.removeprefix("/api") + "/pdf").data
    pdf = "\n".join(p.extract_text() for p in PdfReader(BytesIO(content)).pages)
    for name in ("Sales tax", "Local levy", "MWST", "316.10"):
        assert name in pdf


def test_named_taxes_through_v1_include_discounts_and_manual_opt_out(app):
    c = register(app)
    defaults(c)
    key, _ = new_key(c, can_issue=True)
    rows = [
        {"name": "Service", "price": "112.10"},
        {"name": "Manual", "price": "104", "taxes": [LOCAL, SALE]},
        {"name": "No tax", "price": "50", "tax": "0"},
    ]
    data = dict(BODY, items=rows, tax_inclusive=True, issue=True)
    created = c.post(INVOICES, headers=headers(key), json=data)
    assert created.status_code == 201, created.text
    result = c.get(created.headers["Location"], headers=headers(key)).json
    assert result["totals"]["tax"] == "16.10" and result["totals"]["total"] == "266.10"
    assert result["items"][1]["taxes"] == [LOCAL, SALE]
    assert result["items"][2]["taxes"] == []
    split = {row.get("name"): row["amount"] for row in result["totals"]["taxes"]}
    assert split["Sales tax"] == split["Local levy"] == "4.00" and split["MWST"] == "8.10"
    data.update(discount="10", tax_inclusive=False, items=[{"name": "Paper", "price": "100", "taxes": [SALE, LOCAL]}])
    discounted = c.post(INVOICES, headers=headers(key, "discounted"), json=data)
    assert discounted.json["totals"]["total"] == "93.60"


@pytest.mark.parametrize("invalid", [
    [SALE, SALE], [{"name": "No rate"}], [{"name": "", "rate": "2"}], [{"name": "Tax", "rate": "-1"}],
    [{"name": "Tax", "rate": "99"}, LOCAL], [{"name": "Tax", "rate": "1.0001"}],
    [{"name": "City", "rate": "2", "id": 1}], [{"name": f"T{i}", "rate": "1"} for i in range(11)],
])
def test_reject_invalid_taxes_without_modifying_product_or_invoice(app, invalid):
    c = register(app)
    product = c.post("/api/products", json={"name": "Service", "taxes": [SALE]}).json
    path = f'/api/products/{product["id"]}'
    assert c.put(path, json={"taxes": invalid}).status_code == 422
    assert c.get(path).json["taxes"] == [SALE]
    doc = draft(c)
    invoice = f'/api/invoices/{doc["id"]}'
    assert c.put(invoice, json={"version": doc["version"], "items": [{"taxes": invalid}]}).status_code == 422
    assert c.get(invoice).json["version"] == doc["version"]
