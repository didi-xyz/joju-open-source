"""Access boundaries shared across pages, APIs, attachments and exports."""
from joju_mailbox import verified_post, confirm_in_browser
from io import BytesIO
from urllib.parse import urlsplit
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import expect
import pytest

from app import create_app, receipt_reader
from app.extensions import db


@pytest.fixture
def workspace(monkeypatch):
    app = create_app({"TESTING": True, "DEMO_MODE": True, "SQLALCHEMY_DATABASE_URI": "sqlite://",
                      "SECRET_KEY": "test-module-grants", "WTF_CSRF_ENABLED": False,
                      "OPENAI_API_KEY": "", "SMTP_HOST": None, "RATELIMIT_ENABLED": False})
    monkeypatch.setattr(receipt_reader, "_ocr", lambda image: "Atelier\nDatum: 21. 4. 2025\nTOTAL CHF 9.00")
    with app.app_context():
        db.create_all()
        result = app.test_cli_runner().invoke(args=["seed-demo"])
        assert result.exit_code == 0, result.exception
    owner, worker = app.test_client(), app.test_client()
    owner.post("/login", data={"demo": "1"})
    response = owner.post("/settings/access", json={
        "email": "staff@example.test", "role": "editor", "permissions": ["receipts"]})
    access_id = response.json["members"][0]["id"]
    accept = verified_post(worker, "/invite/accept", json={"token": urlsplit(response.json["link"]).fragment,
            "name": "Employee One", "password": "first-employee"})
    assert accept.location == "/receipts"

    def grant(*areas):
        result = owner.post(f"/settings/access/{access_id}/update",
                            json={"role": "editor", "permissions": list(areas)})
        assert result.status_code == 200

    yield owner, worker, grant
    with app.app_context():
        db.engine.dispose()


def photo(color):
    output = BytesIO()
    Image.new("RGB", (200, 250), color).save(output, "PNG")
    return output.getvalue()


def test_personal_receipt_access_including_search_duplicate_preview_and_zip(workspace):
    owner, worker, grant = workspace
    def send(c, name, color):
        return c.post("/api/receipts", data={"file": (BytesIO(photo(color)), name)}).json
    private = send(owner, "private.png", "red")["receipt"]
    key = private["id"]
    own = send(worker, "mine.png", "green")["receipt"]
    assert worker.get("/api/receipts").json["rows"] == [own]
    assert worker.get("/api/receipts?q=private").json["total"] == 0
    assert worker.get("/api/receipts/export-count").json == {"count": 1}
    assert send(worker, "duplicate.png", "red") == {"duplicate": True}
    assert owner.get("/api/receipts").json["total"] == 2
    for path in ("original", "preview"):
        assert worker.get(f"/receipts/{key}/{path}").status_code == 404
    assert worker.post(f"/api/receipts/{key}/find-date").status_code == 404
    assert worker.put(f"/api/receipts/{key}", json={"version":1,"archived":True}).status_code == 404
    assert worker.put("/api/receipts/preferences", json={"ai":False}).status_code == 403
    with ZipFile(BytesIO(worker.get("/receipts/export.zip").data)) as archive:
        index, path = archive.namelist()
        assert archive.read(path) == photo("green") and path.startswith("2025/04/")
    grant("projects")
    assert worker.get("/receipts/export.xlsx").status_code == 403
    assert worker.get(f"/receipts/{own['id']}/original").status_code == 403


def test_staff_can_edit_a_draft_but_cannot_replace_its_payment_account(workspace):
    owner, worker, grant = workspace
    grant("invoices", "payments", "customers")
    path = "/api/invoices/8"
    doc = worker.get(path).json
    for field in ("iban", "bank", "bic", "payment_instructions"):
        change = {"business": {**doc["business"], field: "Changed"}, "version": doc["version"]}
        assert worker.put(path, json=change).status_code == 403
    change = {"payment_instructions": "Use the new account", "version": doc["version"]}
    assert worker.put(path, json=change).status_code == 403
    assert worker.get(path).json["business"] == doc["business"]
    assert owner.put(path, json=change).status_code == 200
    doc = worker.get(path).json
    assert worker.put(path, json={"version": doc["version"], "notes": "Billable work"}).status_code == 200
    assert worker.get(path).json["payment_instructions"] == "Use the new account"


def test_reminders_follow_invoice_rights_and_revocation(workspace):
    owner, worker, grant = workspace
    url = "/api/invoices/7/reminders"
    version = owner.get(url).json["version"]
    data = {"level": 1, "version": version}
    for permission in ("receipts", "quotes", "projects"):
        grant(permission)
        assert worker.post(url, json=data).status_code == worker.get(url).status_code == 403
    grant("invoices")
    result = worker.post(url, json=data)
    assert result.status_code == 201, result.text
    pdf = result.json["history"][0]["pdf_url"]
    assert worker.get(pdf).mimetype == "application/pdf"
    grant("receipts")
    assert worker.get(pdf).status_code == 403
    assert worker.post(pdf.removesuffix("/pdf") + "/email-draft", json={}).status_code == 403


def test_sales_document_kind_scopes_preview_duplicates_files_and_payments(workspace):
    owner, worker, grant = workspace
    first = owner.post("/api/invoices", json={"kind":"invoice","client_id":"draft-customer"}).json
    doc_id = first["id"]
    attachment = owner.post(f"/api/invoices/{doc_id}/attachments",
                  data={"file": (BytesIO(photo("green")), "image.png")}).json["attachments"][0]
    grant("quotes")
    assert worker.get("/quotes/new").status_code == 200
    quote = worker.post("/api/invoices", json={"kind":"quote","client_id":"q-creation"}).json
    qid = quote["id"]
    preview = f"/api/invoices/{doc_id}/attachments/{attachment['id']}/preview/1"
    assert worker.get(preview).status_code == 403
    assert worker.get(f"/api/invoices/{qid}/attachments/{attachment['id']}/preview/1").status_code == 404
    assert worker.get(f"/invoices/{qid}/edit").status_code == 200
    assert worker.get(f"/invoices/{qid}/pdf").status_code == 200
    for url in ("/invoices", "/api/invoices", "/api/invoices?kind=invoice", "/invoices/new",
                f"/invoices/{doc_id}/pdf", f"/api/invoices/{doc_id}", f"/invoices/{doc_id}/edit",
                attachment["url"], "/api/profile", "/api/customers", "/api/products"):
        assert worker.get(url).status_code == 403, url
    assert worker.post("/api/invoices", json={"kind":"quote","client_id":"draft-customer"}).status_code == 403
    assert worker.post(f"/api/invoices/{qid}/duplicate", json={"kind":"invoice"}).status_code == 403
    assert worker.post("/api/preview", json={"kind":"quote","id":doc_id}).status_code == 403
    grant("invoices")
    assert worker.get(attachment["url"]).status_code == 200
    assert worker.get(preview).mimetype == "image/jpeg"
    assert worker.get(f"/api/invoices/{qid}").status_code == 403
    assert worker.post("/api/invoices/7/payments", json={"amount":"1"}).status_code == 403
    assert worker.get("/api/payments").status_code == 403
    assert worker.get("/api/invoices/1").json["payments"] == []


@pytest.mark.parametrize("kind", ["invoice", "quote"])
def test_draft_customer_picker_does_not_grant_catalog_access(workspace, kind):
    owner, worker, grant = workspace
    doc = owner.post("/api/invoices", json={"kind": kind, "client_id": "contact-draft"}).json
    path = f"/api/invoices/{doc['id']}"
    create, search = path + "/customers", path + "/customers/search"
    details = {"name": "Lago Atelier", "email": "team@lago.test", "city": "Lugano",
               "address": "Via Lago 8", "currency": "EUR", "terms": 14}
    for other in ["receipts", "projects", "invoices" if kind == "quote" else "quotes"]:
        grant(other)
        assert worker.post(create, json=details).status_code == 403
        assert worker.post(search, json={"query": "Lago"}).status_code == 403

    grant(kind + "s")
    added = worker.post(create, json=details)
    assert added.status_code == 201
    customer = added.json
    key = customer["id"]
    assert worker.post(create, json=customer).status_code == 422
    for url in ("/customers", "/customers/export.xlsx", "/api/customers", "/api/customers?q=Lago",
                f"/api/customers/{key}", f"/customers/{key}"):
        assert worker.get(url).status_code == 403
    assert worker.post("/api/customers", json=details).status_code == 403
    assert worker.put(f"/api/customers/{key}", json={"name": "Changed"}).status_code == 403
    assert worker.delete(f"/api/customers/{key}").status_code == 403
    for q in ("", "   ", "L", "%%", "__"):
        assert worker.post(search, json={"query": q}).json == []
    matches = worker.post(search, json={"query": "TEAM@LAGO"}).json
    assert matches == [{"id": key, "name": details["name"], "email": details["email"], "city": "Lugano"}]
    assert worker.post(search, json={"id": key, "query": "other"}).status_code == 404
    assert worker.post(search, json={"id": key, "query": "Lago"}).json == customer
    for i in range(10):
        owner.post("/api/customers", json={"name": f"Bounded client {i}"})
    assert len(worker.post(search, json={"query": "bounded", "limit": 500}).json) == 8

    # Neither a foreign document nor a foreign customer can be used for lookup or linking.
    outsider = worker.application.test_client()
    verified_post(outsider, "/register", data={"company": "Other", "name": "Other", "password": "another-account",
                                     "email": "owner@other.test"})
    foreign = outsider.post("/api/customers", json={"name": "Lago Archive"}).json
    foreign_doc = outsider.post("/api/invoices", json={"kind": kind, "client_id": "another-doc"}).json
    assert worker.post(f"/api/invoices/{foreign_doc['id']}/customers", json=details).status_code == 404
    assert worker.post(search, json={"query": "Lago", "id": foreign["id"]}).status_code == 404
    assert worker.put(path, json={"version": doc["version"], "customer": foreign}).status_code == 404
    saved = worker.put(path, json={"version": doc["version"], "customer": customer}).json
    assert saved["customer"] == customer
    owner.delete(f"/api/customers/{key}")
    assert worker.post(search, json={"query": "Lago"}).json == []
    modified = worker.put(path, json={"version": saved["version"],
                                      "customer": {**customer, "address": "Temporary address"}})
    assert modified.json["customer"]["id"] == key
    assert owner.get(f"/api/customers/{key}").json["address"] == "Via Lago 8"
    copy = worker.post(path + "/duplicate", json={})
    assert copy.status_code == 200 and copy.json["customer"]["address"] == "Temporary address"
    assert not copy.json["customer"].get("id")
    new = worker.post("/api/invoices", json={"client_id": "other-draft", "kind": kind}).json
    assert worker.put(f"/api/invoices/{new['id']}", json={
        "version": new["version"], "customer": customer,
    }).status_code == 404
    if kind == "invoice":
        assert worker.post("/api/invoices/1/customers", json=details).status_code == 409
        assert worker.post("/api/invoices/1/customers/search", json={"query": "La"}).status_code == 409


def test_removing_project_access_closes_running_timer(workspace):
    owner, worker, grant = workspace
    project = owner.post("/api/projects", json={"name": "Installation"}).json
    grant("projects")
    timer = worker.post("/api/projects/timer/start", json={"project_id": project["id"]})
    assert timer.status_code == 201
    grant("projects", "customers")
    assert worker.get("/api/projects/time").json["timer"]["id"] == timer.json["id"]
    grant("receipts")
    assert worker.get("/api/projects/time").status_code == 403
    grant("projects")
    data = worker.get("/api/projects/time").json
    assert not data["timer"] and data["seconds"] > 0


def test_mobile_staff_can_create_then_reuse_a_customer_without_directory_access(page, live_url, browser):
    page.goto(live_url + "/login")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    invitation = page.request.post(live_url + "/settings/access", headers={
        "X-CSRFToken": page.locator("meta[name=csrf-token]").get_attribute("content"),
    }, data={"email": "sales@example.test", "role": "editor", "permissions": ["invoices", "quotes"]})
    assert invitation.status == 201
    sales = browser.new_page(viewport={"width": 360, "height": 780})
    sales.set_default_timeout(10000)
    errors = []
    sales.on("pageerror", lambda error: errors.append(str(error)))
    sales.on("response", lambda res: errors.append(res.url) if res.status >= 400 else None)
    sales.goto(invitation.json()["link"])
    sales.get_by_label("Your name").fill("Sam")
    sales.locator("input[type=password]").fill("sample-sales-password")
    sales.locator("[name=accept_terms]").check()
    sales.get_by_role("button", name="Create account and accept").click()
    confirm_in_browser(sales)
    sales.wait_for_url("**/invoices")
    sales.set_viewport_size({"width": 1024, "height": 780})
    expect(sales.locator(".main-links > a")).to_have_text(["Invoices", "Quotes"])
    expect(sales.locator(".nav-more button")).to_be_hidden()
    expect(sales.locator(".settings-nav, .main-links a[href='/payroll']")).to_have_count(0)
    sales.locator(".nav-account > button").click()
    expect(sales.locator(".nav-account .change-company")).to_be_visible()
    sales.set_viewport_size({"width": 360, "height": 780})
    sales.goto(live_url + "/invoices/new")
    lookup = sales.get_by_role("combobox", name="Search customers")
    lookup.fill("Bern Studio")
    sales.locator("#customer-results .create-row").click()
    dialog = sales.get_by_role("dialog")
    expect(dialog.get_by_label("Company or name")).to_have_value("Bern Studio")
    dialog.get_by_label("Currency").select_option("EUR")
    dialog.get_by_label("Email").fill("hello@bern.test")
    dialog.get_by_label("Street and number").fill("Marktgasse 5")
    with sales.expect_response(lambda r: r.request.method == "PUT" and "/api/invoices/" in r.url) as saved:
        dialog.get_by_role("button", name="Save and use").click()
    assert saved.value.ok
    customer = sales.request.get(saved.value.url).json()["customer"]
    assert customer["id"] and customer["name"] == "Bern Studio"
    expect(sales.locator(".customer-main")).to_contain_text("Bern Studio")
    sales.goto(live_url + "/quotes/new")
    lookup.fill("hello@bern")
    expect(sales.locator("#customer-results [role=option]").first).to_contain_text("Bern Studio")
    with sales.expect_response(lambda r: r.request.method == "PUT" and "/api/invoices/" in r.url) as reused:
        lookup.press("Enter")
    assert reused.value.ok and sales.request.get(reused.value.url).json()["customer"] == customer
    expect(sales.locator(".formats select").nth(1)).to_have_value("EUR")
    sales.get_by_role("button", name="Edit billing details").click()
    expect(dialog.get_by_label("Street and number")).to_have_value("Marktgasse 5")
    dialog.get_by_label("Street and number").fill("Other address")
    with sales.expect_response(lambda r: r.request.method == "PUT" and "/api/invoices/" in r.url) as changed:
        dialog.get_by_role("button", name="Apply changes").click()
    assert changed.value.ok and sales.request.get(changed.value.url).json()["customer"]["address"] == "Other address"
    assert page.request.get(live_url + f"/api/customers/{customer['id']}").json() == customer
    assert sales.locator(".edit-body").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert not errors
    sales.close()


def test_one_area_at_a_time(workspace):
    owner, worker, grant = workspace
    paths = {
        "receipts": ["/receipts","/api/receipts"],
        "customers": ["/customers","/api/customers","/customers/1","/customers/export.xlsx"],
        "payments": ["/payments","/api/payments"],
        "products": ["/products","/api/products"],
        "statistics": ["/statistics","/statistics/export.csv?start=2000-01-01&end=2099-12-31"],
        "invoices": ["/invoices","/api/invoices","/invoices/7"],
        "quotes": ["/quotes","/api/invoices?kind=quote"],
        "projects": ["/projects","/api/projects","/api/projects/time"],
    }
    for current in paths:
        grant(current)
        assert worker.get("/").location == "/" + current
        for area, routes in paths.items():
            for path in routes:
                result = worker.get(path)
                assert result.status_code == (200 if area == current else 403), (current, path)
        for forbidden in ("/dashboard","/settings","/settings/access","/settings/api","/api/settings/keys"):
            assert worker.get(forbidden).status_code == 403


def test_receipt_date_suggestion_display_and_local_retry(page, live_url, monkeypatch):
    monkeypatch.setattr(receipt_reader, "_ocr", lambda image: "Beleg\nKaufdatum 16. 05. 2025\nSumme 10.00")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(live_url + "/")
    page.locator(".demo-button").click()
    page.wait_for_url("**/edit")
    page.goto(live_url + "/receipts")
    def send(color):
        page.locator("[x-ref=upload]").set_input_files(
            {"name":color+".png", "mimeType":"image/png", "buffer":photo(color)})
    send("green")
    row = page.locator(".rc-row").first
    expect(row).to_contain_text("16.05.2025")
    expect(row.locator(".rc-unfiled")).to_be_visible()
    row.click()
    detail = page.locator(".rc-review")
    expect(detail.get_by_label("Purchase date")).to_have_value("2025-05-16")
    expect(detail.get_by_label("Year", exact=True)).to_have_value("2025")
    expect(detail.get_by_role("combobox",name="Month")).to_have_value("05")
    detail.get_by_role("button",name="Save receipt").click()
    expect(row.locator(".rc-unfiled")).to_be_hidden()
    assert page.request.get(live_url + "/api/receipts?folder=2025-05").json()["total"] == 1
    monkeypatch.setattr(receipt_reader, "_ocr", lambda image: "")
    send("blue")
    expect(page.locator(".rc-row")).to_have_count(2)
    row.click()
    monkeypatch.setattr(receipt_reader, "_ocr", lambda image: "Kaufdatum 06.04.25")
    detail.get_by_role("button",name="Look for the date again").click()
    expect(detail.get_by_label("Purchase date")).to_have_value("2025-04-06")
    page.keyboard.press("Escape")
    assert page.request.get(live_url + "/api/receipts?folder=unfiled").json()["rows"][0]["day"] == ""
