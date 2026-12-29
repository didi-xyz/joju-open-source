from decimal import Decimal

import pytest

from app.finance import calculate


def test_exclusive_tax_and_discounts():
    data = {
        "items": [
            {"price": "10.005", "tax": "8.1"},
            {"price": "100", "quantity": "2", "tax": "8.1", "discount": "5"},
            {"price": "50", "tax": "2.6"},
        ],
        "discount": "10", "discount_type": "percent", "shipping": "4.95",
    }
    assert calculate(data, Decimal("20")) == {
        "lines": ["10.01", "190.00", "50.00"], "subtotal": "250.01", "discount": "25.00",
        "taxes": [{"rate": "2.6", "amount": "1.17"}, {"rate": "8.1", "amount": "14.58"}],
        "shipping": "4.95", "tax": "15.75", "total": "245.71", "paid": "20.00", "balance": "225.71",
    }


def test_inclusive_tax_and_fixed_discount():
    totals = calculate({
        "items": [{"quantity": "2", "price": "108.10", "tax": "8.1"}],
        "discount": "108.10", "discount_type": "fixed", "tax_inclusive": True,
    })
    assert totals["total"] == "108.10"
    assert totals["tax"] == "8.10"


@pytest.mark.parametrize("currency,expected", [("CHF", "5.51"), ("JPY", "6"), ("KWD", "5.505")])
def test_currency_precision(currency, expected):
    assert calculate({"currency": currency, "items": [{"price": "5.505"}]})["total"] == expected


@pytest.mark.parametrize("value", ["Infinity", "NaN", "-1", "1e3", "3.00001", "1" * 100, True, 0.1])
def test_invalid_amounts(value):
    with pytest.raises(ValueError):
        calculate({"items": [{"price": value}]})


CITY = {"name": "City", "rate": "5"}
STATE = {"name": "State", "rate": "5.000"}


def test_named_parallel_taxes_use_the_same_discounted_base():
    totals = calculate({
        "items": [{"price": "100", "discount": "10", "tax": "99", "taxes": [STATE, CITY]}],
        "discount": "10", "shipping": "4",
    })
    assert totals["subtotal"] == "90.00" and totals["discount"] == "9.00"
    assert totals["taxes"] == [
        {"name": "City", "rate": "5", "amount": "4.05"},
        {"name": "State", "rate": "5", "amount": "4.05"},
    ]
    assert totals["tax"] == "8.10" and totals["total"] == "93.10"


def test_exclusive_rates_round_once_across_overlapping_sets_and_keep_legacy_rows():
    totals = calculate({"items": [
        {"price": "0.05", "taxes": [CITY]},
        {"price": "0.05", "taxes": [CITY, STATE]},
        {"price": "0.05", "tax": "5", "taxes": []},
        {"price": "10", "taxes": [{"name": "City", "rate": "6"}]},
    ]})
    assert totals["taxes"] == [
        {"rate": "5", "amount": "0.00"},
        {"name": "City", "rate": "5", "amount": "0.01"},
        {"name": "State", "rate": "5", "amount": "0.00"},
        {"name": "City", "rate": "6", "amount": "0.60"},
    ]


@pytest.mark.parametrize("currency, gross, unit", [
    ("CHF", "0.11", "0.01"), ("JPY", "11", "1"), ("KWD", "0.011", "0.001"),
])
def test_included_taxes_reconcile_half_unit_ties_and_reordered_rates(currency, gross, unit):
    data = {"currency": currency, "tax_inclusive": True, "items": [{"price": gross, "taxes": [STATE, CITY]}]}
    single = calculate(data)
    assert single["tax"] == unit and single["total"] == gross
    assert single["taxes"][0]["amount"] == unit and Decimal(single["taxes"][1]["amount"]) == 0
    data["items"].append({"price": gross, "taxes": [CITY, STATE]})
    both = calculate(data)
    assert [t["amount"] for t in both["taxes"]] == [unit, unit]
    assert Decimal(both["tax"]) == 2 * Decimal(unit)


def test_shared_included_rate_carries_its_rounding_difference_between_sets():
    county = {"name": "County", "rate": "5"}
    items = [
        {"price": "0.11", "taxes": [STATE, CITY]},
        {"price": "0.11", "taxes": [CITY, county]},
    ]
    totals = calculate({"tax_inclusive": True, "items": items})
    assert totals == calculate({"tax_inclusive": True, "items": items[::-1]})
    assert totals["tax"] == "0.02" and totals["total"] == "0.22"
    assert totals["taxes"][0] == {"name": "City", "rate": "5", "amount": "0.01"}


def test_editor_estimates_match_saved_tax_groups(page, live_url):
    page.goto(live_url + "/free?lang=en")
    levy = {"name": "Übernachtung", "rate": "2.125"}
    rows = [
        {"price": "0.11", "taxes": [STATE, CITY]},
        {"price": "21.9465", "quantity": "3.5", "discount": "5.5", "taxes": [CITY, levy]},
        {"price": "0.11", "taxes": [CITY, STATE]},
        {"price": "1.18", "taxes": [levy]},
        {"price": "1.15", "tax": "5"},
        {"price": "14.922", "taxes": [levy, {"name": "Free", "rate": "0"}]},
    ]
    documents = [
        {"currency": currency, "items": items, "tax_inclusive": inclusive, "shipping": "2",
         "discount_type": kind, "discount": "7"}
        for currency in ("CHF", "KWD", "JPY") for inclusive in (False, True)
        for kind in ("percent", "fixed") for items in (rows, rows[::-1])
    ]
    estimates = page.evaluate("docs => docs.map(estimate)", documents)
    for document, estimate in zip(documents, estimates, strict=True):
        saved = calculate(document)
        assert estimate == {k: v for k, v in saved.items() if k not in ("balance", "paid")}
        assert sum(Decimal(t["amount"]) for t in saved["taxes"]) == Decimal(saved["tax"])
