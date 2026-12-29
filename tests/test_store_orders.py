"""Read-only store adapters with synthetic stores and a real isolated Joju API."""
from decimal import Decimal

import pytest

from app.assistant import Proposal
from app.models import Invoice
from app.static.api import store_orders as sync
from test_assistant import application, decide, grant, register  # noqa: F401


def woo():
    return {
        "status": "processing", "date_paid_gmt": "2026-11-02T05:17:10", "currency": "CHF",
        "id": 902, "number": "0051", "refunds": [], "fee_lines": [], "coupon_lines": [],
        "discount_total": "0.00", "discount_tax": "0.00", "total": "108.10", "total_tax": "8.10",
        "billing": {"company": "Studio AG", "address_1": "Bahnhofstrasse 8", "postcode": "8001",
                    "city": "Zürich", "country": "CH", "email": "test@private.invalid"},
        "tax_lines": [{"rate_id": 51, "rate_percent": Decimal("8.1"), "compound": False}],
        "line_items": [{"quantity": 2, "name": "Cards", "total": "90.00", "total_tax": "7.29",
                        "taxes": [{"id": 51}]}],
        "shipping_lines": [{"method_title": "Post", "total": "10.00", "total_tax": "0.81", "taxes": [{"id": 51}]}],
    }


def money(value):
    return {"shopMoney": {"currencyCode": "CHF", "amount": value}}


def shopify():
    return {
        "legacyResourceId": "902", "name": "#51", "cancelledAt": None, "edited": False, "test": False,
        "currencyCode": "CHF", "presentmentCurrencyCode": "CHF", "displayFinancialStatus": "PAID",
        "totalRefundedSet": money("0"), "totalDiscountsSet": money("0"), "totalTipReceivedSet": money("0"),
        "currentTotalAdditionalFeesSet": None, "currentTotalDutiesSet": None, "taxesIncluded": True,
        "currentTotalPriceSet": money("108.10"), "currentTotalTaxSet": money("8.10"),
        "billingAddress": {"company": "Studio AG", "address1": "Bahnhofstrasse 8", "zip": "8001",
                           "city": "Zürich", "countryCodeV2": "CH", "address2": None},
        "lineItems": {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"quantity": 2, "currentQuantity": 2, "name": "Cards", "originalUnitPriceSet": money("54.05"),
             "isGiftCard": False, "taxLines": [{"ratePercentage": Decimal("8.1"), "priceSet": money("8.10")}]},
        ]},
        "shippingLines": {"pageInfo": {"hasNextPage": False}, "nodes": []},
    }


def fake_platform(monkeypatch):
    monkeypatch.setenv("WOO_HOST", "shop.example.test")
    monkeypatch.setenv("WOO_CONSUMER_KEY", "mock")
    monkeypatch.setenv("WOO_CONSUMER_SECRET", "mocksecret")
    monkeypatch.setenv("SHOPIFY_HOST", "example.myshopify.com")
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "mockshopify")
    monkeypatch.delenv("JOJU_API_KEY", raising=False)
    monkeypatch.setattr(sync.time, "sleep", lambda _: None)


def source(host, path, headers, payload):
    if host == "shop.example.test":
        assert payload is None and "modified_after=" in path and "consumer_secret" not in path
        assert headers["Authorization"].startswith("Basic ")
        return [{**woo(), "status": "on-hold"}, woo()]
    assert host == "example.myshopify.com"
    assert path.endswith("/graphql.json") and headers == {"X-Shopify-Access-Token": "mockshopify"}
    assert "financial_status:paid" in payload["variables"]["query"]
    return {"data": {"orders": {"pageInfo": {"hasNextPage": False}, "nodes": [shopify()]}}}


@pytest.mark.parametrize("platform", ("woo", "shopify"))
def test_dry_preview_approval_replay(application, monkeypatch, platform, capsys):
    fake_platform(monkeypatch)
    owner = register(application)
    client = application.test_client()
    auth, _ = grant(owner, ["invoice_drafts"])
    seen = []

    def call(host, path, headers, payload=None):
        if host != "joju.invalid":
            return source(host, path, headers, payload)
        assert path in ("/api/v1/assistant/preview", "/api/v1/assistant/requests")
        assert headers["Authorization"] == auth["Authorization"]
        assert "test@private.invalid" not in str(payload)
        seen.append(path)
        result = client.post(path, headers=headers, json=payload)
        assert result.status_code in (200, 201), result.json
        return result.json

    monkeypatch.setattr(sync, "call", call)
    args = ["--store", platform, "--since", "2026-11-01"]
    assert sync.main(args) == 0 and not seen
    monkeypatch.setenv("JOJU_API_KEY", auth["Authorization"].split()[1])
    assert sync.main(args + ["--preview"]) == 0
    assert seen == ["/api/v1/assistant/preview"]
    assert sync.main(args + ["--submit"]) == 0
    assert sync.main(args + ["--submit"]) == 0
    with application.app_context():
        assert not Invoice.query.count()
        item = Proposal.query.one()
        row_id = item.id
        assert item.state == "pending"
        assert item.payload["totals"]["total"] == "108.10"
        assert item.payload["totals"]["tax"] == "8.10"
        assert "PAID" in item.payload["reference"]
        assert item.payload["tax_inclusive"] == (platform == "shopify")
    assert decide(owner, row_id).status_code == 303
    assert sync.main(args + ["--submit"]) == 0
    with application.app_context():
        draft = Invoice.query.one()
        assert draft.state == "draft" and draft.total == Decimal("108.10")
        assert draft.options["tax_inclusive"] == (platform == "shopify")
    output = capsys.readouterr().out
    assert "Studio AG" not in output and "approved" in output


@pytest.mark.parametrize("platform, changes", [
    ("woo", {"discount_total": "5.99"}), ("woo", {"refunds": [{"id": 8}]}),
    ("woo", {"total": "108.11"}), ("woo", {"date_paid_gmt": ""}),
    ("woo", {"tax_lines": [{"rate_id": 51, "compound": False, "rate_percent": "7.7"}]}),
    ("shopify", {"test": True}), ("shopify", {"currentTotalPriceSet": money("108.09")}),
    ("shopify", {"presentmentCurrencyCode": "EUR"}), ("shopify", {"edited": True}),
    ("shopify", {"currentTotalAdditionalFeesSet": money("1.00")}),
    ("shopify", {"shippingLines": {"pageInfo": {"hasNextPage": True}}}),
])
def test_bad_orders_stay_local(monkeypatch, platform, changes):
    fake_platform(monkeypatch)
    monkeypatch.setenv("JOJU_API_KEY", "fake")
    monkeypatch.setattr(sync, "call", lambda *a: pytest.fail("unsupported orders may not leave the runner"))
    order = {**(woo() if platform == "woo" else shopify()), **changes}
    assert sync.sync(platform, "shop.example.test", [order], "submit") == 2


def test_mismatched_joju_tax_prevents_submit(monkeypatch):
    fake_platform(monkeypatch)
    monkeypatch.setenv("JOJU_API_KEY", "mock")

    def wrong_tax(host, path, headers, payload):
        assert path.endswith("/preview")
        return {"preview": {"currency": "CHF", "totals": {"total": "108.10", "tax": "8.09"}}}

    monkeypatch.setattr(sync, "call", wrong_tax)
    assert sync.sync("woo", "shop.example.test", [woo()], "submit") == 2


def test_graphql_error_and_wrong_destination_fail_closed(monkeypatch):
    fake_platform(monkeypatch)
    monkeypatch.setattr(sync, "call", lambda *args: {"errors": [{"message": "store unavailable"}]})
    args = ["--store", "shopify", "--days", "2", "--submit"]
    monkeypatch.setenv("JOJU_API_KEY", "mock")
    assert sync.main(args) == 1
    monkeypatch.setattr(sync, "call", lambda *a: pytest.fail("invalid domain"))
    monkeypatch.setenv("SHOPIFY_HOST", "example.myshopify.com.example.test")
    assert sync.main(args) == 1
