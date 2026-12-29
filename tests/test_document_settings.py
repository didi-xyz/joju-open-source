"""Document-level settings, numbering safety and printed discount details."""
from datetime import date
from io import BytesIO
from uuid import uuid4

from playwright.sync_api import expect
from pypdf import PdfReader
import pytest

from app import create_app
from app.extensions import db
from app.guest import initial_document
from app.models import BusinessProfile
from app.services import new_business


@pytest.fixture
def client():
    app = create_app({
        "TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False, "SECRET_KEY": "document-settings-test", "SMTP_HOST": None,
    })
    with app.app_context():
        db.create_all()
        new_business("Test", "Sample", "test@example.test", "test-workspace-password")
        db.session.commit()
    c = app.test_client()
    assert c.post("/login", data={"email": "test@example.test", "password": "test-workspace-password"}).status_code == 302
    yield c
    with app.app_context():
        db.engine.dispose()


def draft(client, kind):
    created = client.post("/api/invoices", json={"kind": kind, "client_id": uuid4().hex})
    assert created.status_code == 201
    return created.json


def duration(doc):
    return (date.fromisoformat(doc["due_date"]) - date.fromisoformat(doc["issue_date"])).days


def test_quote_settings_numbering_validation_and_snapshots(client):
    profile = client.get("/api/profile").json
    assert profile["next_number"] == profile["quote_next_number"] == 1
    setup = {
        "prefix": "RE-", "next_number": 301, "terms": 14,
        "notes": "Invoice note", "conditions": "Invoice conditions", "payment_instructions": "Bank transfer",
        "quote_prefix": "OF-", "quote_next_number": 41, "quote_terms": 45,
        "quote_notes": "Scope", "quote_conditions": "Quote conditions",
    }
    settings = client.put("/api/profile", json=setup)
    assert settings.status_code == 200
    assert setup.items() <= settings.json.items()
    quote = draft(client, "quote")
    assert quote["number"] == "OF-0041" and duration(quote) == quote["terms"] == 45
    assert quote["business"]["terms"] == 14 and "quote_notes" not in quote["business"]
    assert (quote["notes"], quote["conditions"], quote["payment_instructions"]) == ("Scope", "Quote conditions", "")
    path = f"/api/invoices/{quote['id']}"
    converted = client.post(path + "/duplicate", json={"kind": "invoice"}).json
    assert duration(converted) == 14 and converted["number"] == "RE-0301"
    assert (converted["notes"], converted["conditions"], converted["payment_instructions"]) == (
        "Invoice note", "Invoice conditions", "Bank transfer")
    assert client.put("/api/profile", json={"quote_terms": 7, "quote_notes": "New scope"}).status_code == 200
    assert client.get(path).json["notes"] == "Scope"
    assert duration(client.get(path).json) == 45
    assert duration(client.post(path + "/duplicate", json={}).json) == 45
    new = draft(client, "quote")
    assert duration(new) == 7 and new["notes"] == "New scope" and new["number"] == "OF-0043"
    for invalid in ({"quote_terms": -1}, {"quote_terms": 3651}, {"quote_conditions": "a" * 10001},
                    {"quote_next_number": 0}, {"next_number": "1e9"}, {"quote_next_number": True}):
        assert client.put("/api/profile", json=invalid).status_code == 422
    # A stale update rolls back both number changes and the business profile.
    conflict = client.put("/api/profile", json={"quote_next_number": 43, "next_number": 500, "prefix": "BAD"})
    assert conflict.status_code == 409
    assert draft(client, "invoice")["number"] == "RE-0302"
    assert draft(client, "quote")["number"] == "OF-0044"


def test_previous_shared_defaults_are_carried_forward_once(client):
    with client.application.app_context():
        row = BusinessProfile.query.one()
        row.details = {"name": "Old company", "terms": 20, "notes": "Shared", "conditions": "Previously shared"}
        db.session.commit()
    profile = client.get("/api/profile").json
    assert profile["quote_terms"] == 20 and profile["quote_notes"] == "Shared"
    assert client.put("/api/profile", json={"terms": 15, "notes": "Invoices"}).status_code == 200
    quote = draft(client, "quote")
    assert duration(quote) == 20 and quote["notes"] == "Shared" and quote["conditions"] == "Previously shared"
    assert duration(draft(client, "invoice")) == 15


def pdf_text(response):
    assert response.status_code == 200 and response.mimetype == "application/pdf"
    return " ".join(" ".join(page.extract_text().split()) for page in PdfReader(BytesIO(response.data)).pages)


@pytest.mark.parametrize("template,kind,language,label", [
    ("swiss", "invoice", "de", "Rabatt"),
    ("modern", "quote", "fr", "Remise"),
    ("classic", "invoice", "it", "Sconto"),
])
def test_line_and_document_discounts_match_saved_pdf(client, template, kind, language, label):
    doc = draft(client, kind)
    url = f"/api/invoices/{doc['id']}"
    result = client.put(url, json={
        "version": doc["version"], "language": language, "discount": "15", "discount_type": "percent",
        "customer": {"name": "Alpine"}, "branding": {"template": template, "show_description": False},
        "items": [{"name": "Studio", "quantity": "2", "price": "100", "discount": "10", "description": "hidden"}],
    })
    assert result.status_code == 200
    preview = client.post("/api/preview", json=result.json).json
    assert preview["totals"]["total"] == "153.00"
    assert client.post(url + "/issue", json={"version": result.json["version"]}).status_code == 200
    for text in (preview["html"], pdf_text(client.get(f"/invoices/{doc['id']}/pdf"))):
        assert f"{label} 10%" in text and f"{label} 15%" in text and "hidden" not in text
        assert "−20" in text and "−27" in text and "153" in text


def test_guest_fixed_discount_and_line_rounding(client):
    data = initial_document("en")
    data.update(discount="1", discount_type="fixed")
    data["business"]["name"] = "Sample"
    data["customer"]["name"] = "Customer"
    data["items"][0].update(name="Sample work", price="10.005", quantity="1", discount="10")
    preview = client.post("/free/preview", json=data).json
    assert preview["totals"]["total"] == "8.00"
    for text in (preview["html"], pdf_text(client.post("/free/pdf", json=data))):
        assert "Discount 10% · −1.01" in text and "−1.00" in text and "Discount 1%" not in text


def test_quote_settings_mobile_and_customer_terms(page, live_url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(8500)
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    page.goto(live_url + "/settings#quotes")
    page.get_by_label("Quote prefix (optional)").fill("OF-")
    page.get_by_label("Next quote number").fill("41")
    page.get_by_label("Validity (days)").fill("45")
    page.get_by_label("Quote notes").fill("Offer text")
    expect(page.locator('[data-tab="quotes"]')).to_contain_text("OF-0041")
    assert page.locator(".main-scroll").evaluate("e => e.scrollWidth <= e.clientWidth")
    with page.expect_response(lambda r: r.url.endswith("/api/profile") and r.request.method == "PUT") as result:
        page.get_by_role("button", name="Save settings").click()
    assert result.value.ok and "next_number" not in result.value.request.post_data_json
    page.reload()
    expect(page.get_by_label("Validity (days)")).to_have_value("45")
    page.goto(live_url + "/quotes/new")
    expect(page.get_by_label("Quote no.")).to_have_value("OF-0041")
    customer = page.get_by_role("combobox", name="Search customers")
    customer.fill("lind")
    with page.expect_response(lambda r: "/api/invoices/" in r.url and r.request.method == "PUT") as saved:
        page.get_by_role("option", name="Atelier Linden", exact=False).click()
    assert saved.value.ok and duration(page.request.get(saved.value.url).json()) == 45
    start = date.fromisoformat(page.get_by_label("Issue date", exact=True).input_value())
    end = date.fromisoformat(page.get_by_label("Valid until", exact=True).input_value())
    assert (end - start).days == 45
    assert not errors
