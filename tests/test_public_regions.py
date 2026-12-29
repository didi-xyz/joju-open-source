"""Optional proxy country hints for public examples and editable defaults."""
import json
import re

import pytest

from app import create_app


@pytest.fixture()
def client():
    return create_app({
        "TESTING": True, "SECRET_KEY": "public-region-test",
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False, "TRUST_PROXY": True,
        "TRUSTED_COUNTRY_HEADER": "X-Visitor-Country",
    }).test_client()


def edge(code):
    return {"X-Visitor-Country": code}


@pytest.mark.parametrize("lang, signup", [
    ("de", "Konto erstellen"), ("fr", "Créer un compte"), ("it", "Crea account"), ("en", "Create account"),
])
def test_free_offer_is_limited_to_guest_invoicing(client, lang, signup):
    for code in ("CH", "DE"):
        home = client.get(f"/{lang}/", headers=edge(code)).text
        head = home.split("</head>", 1)[0]
        assert not re.search(r"\b(free|gratis|gratuit\w*|kostenlos\w*)\b", head, re.I)
        assert f'href="/register?lang={lang}">{signup} ' in home
    editor = client.get("/free?lang=" + lang).text
    assert f'href="/register?lang={lang}">{signup} ' in editor


@pytest.mark.parametrize("lang, swiss_text", [
    ("de", "QR-Rechnung"), ("fr", "QR-facture"), ("it", "fatture QR"), ("en", "QR invoices"),
])
def test_homepage_changes_market_independently_of_language(client, lang, swiss_text):
    path = f"/{lang}/"
    swiss = client.get(path, headers=edge("CH"))
    assert swiss.status_code == 200 and "no-store" in swiss.headers["Cache-Control"]
    # The visible page must explain QR invoicing, even if the metadata also mentions it.
    assert swiss_text.casefold() in swiss.text.split("<main", 1)[1].casefold()
    assert 'class="sample-slip"' in swiss.text and "CHF" in swiss.text
    assert f'href="/free?lang={lang}&amp;qr=1"' in swiss.text
    if lang == "en":
        assert 'Run your Swiss business <em>in one place' in swiss.text
        assert 'Create QR invoices, track expenses, manage projects and prepare payslips.' in swiss.text
    if lang == "de":
        assert 'Deine Rechnungen. Deine Kunden. <em>Alles an einem Ort<span>.</span></em>' in swiss.text
        assert 'QR-Rechnungen, Angebote und Ausgaben einfach verwalten.' in swiss.text
    for code in ("DE", "AT", "FR", "XX", "T1", "CH,DE"):
        html = client.get(path, headers=edge(code)).text
        assert swiss_text.casefold() not in html.casefold() and 'class="sample-slip"' not in html
        assert "Atelier Bern" not in html and 'class="sample-terms"' in html
        assert "EUR" in html and f'href="/free?lang={lang}"' in html
        assert 'class="qr-start"' not in html


def test_no_market_guess_from_untrusted_headers_or_language(client):
    for headers in ({}, {"X-Country": "CH"}, {"Accept-Language": "de-CH"}):
        assert 'class="sample-terms"' in client.get("/", follow_redirects=True, headers=headers).text
    for config in ({"TRUST_PROXY": False}, {"TRUST_PROXY": True, "TRUSTED_COUNTRY_HEADER": ""}):
        client.application.config.update(config)
        assert 'class="sample-terms"' in client.get("/", follow_redirects=True, headers=edge("CH")).text


def test_only_configured_country_header_is_used(client):
    client.application.config["TRUSTED_COUNTRY_HEADER"] = "X-Region"
    headers = {**edge("DE"), "X-Region": "ch"}
    assert 'class="sample-slip"' in client.get("/en/", headers=headers).text
    client.application.config["TRUSTED_COUNTRY_HEADER"] = "X_Region"
    assert 'class="sample-terms"' in client.get("/en/", headers=headers).text


@pytest.mark.parametrize("code, currency", [("CH", "CHF"), ("DE", "EUR"), ("AT", "EUR"), ("US", "USD")])
def test_free_invoice_has_editable_local_defaults(client, code, currency):
    html = client.get("/free?lang=en", headers=edge(code)).text
    doc = json.loads(re.search(r'id="editor-data">(.+?)</script>', html, re.S).group(1))["invoice"]
    assert doc["business"]["country"] == doc["customer"]["country"] == code
    assert doc["currency"] == doc["business"]["currency"] == doc["customer"]["currency"] == currency
    assert doc["branding"]["template"] == ("swiss" if code == "CH" else "modern")
    assert "Swiss QR" not in html.split("</head>")[0]


def test_company_country_overrides_visitor_for_guest_qr(client):
    data = {"business": {"country": "DE"}, "branding": {"swiss_qr": True}}
    preview = client.post("/free/preview", headers=edge("CH"), json=data)
    assert preview.status_code == 200 and not preview.json["warning"]
    assert "Payment part" not in preview.json["html"]
    # A Swiss business owner travelling abroad can still turn on the QR section.
    data["business"]["country"] = "CH"
    preview = client.post("/free/preview", headers=edge("DE"), json=data)
    assert "Swiss QR" in preview.json["warning"]
