"""The public editor should work without any account state, even across UI changes."""
from io import BytesIO
from urllib.parse import urlsplit

import pytest
from PIL import Image
from playwright.sync_api import expect
from pypdf import PdfReader


def test_first_visit_language_actions_and_api_footer(page, live_url):
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(live_url + "/")
    topics = {
        "de": ("Rechnungen", "Angebote", "Ausgaben", "Zahlungen", "Projektstunden", "Monatsberichte", "Lohnabrechnungen", "Zugriffsrechte"),
        "fr": ("factures", "devis", "dépenses", "paiements", "heures", "rapports", "fiches de salaire", "droits d’accès"),
        "it": ("fatture", "preventivi", "spese", "pagamenti", "ore", "report", "buste paga", "permessi"),
        "en": ("invoices", "quotes", "expenses", "payments", "project hours", "monthly results", "payslips", "permissions"),
    }
    for lang, heading, audience, action in (
        ("de", "Deine Firma an einem Ort.", "KMU und Selbstständige", "Gratis Rechnung erstellen"),
        ("fr", "Gérez votre activité au même endroit.", "PME et les indépendants", "Créer une facture gratuite"),
        ("it", "Gestisci la tua attività in un unico posto.", "PMI e liberi professionisti", "Crea una fattura gratis"),
        ("en", "Run your business in one place.", "SMEs and freelancers", "Create a free invoice"),
    ):
        page.locator(".site-lang select").select_option(lang)
        page.wait_for_url("**/" + lang + "/")
        expect(page.get_by_role("heading", level=1)).to_have_text(heading, use_inner_text=True)
        expect(page.locator(".welcome")).to_contain_text(audience)
        invoice = page.get_by_role("link", name=action, exact=True)
        expect(invoice).to_have_attribute("href", "/free?lang=" + lang)
        expect(page.locator(".try-demo")).to_have_attribute("action", "/demo?lang=" + lang)
        expect(page.locator(".site-register")).to_have_attribute("href", "/register?lang=" + lang)
        page.evaluate("document.fonts.ready")
        for width, height in ((320, 568), (360, 740)):
            page.set_viewport_size({"width": width, "height": height})
            for control in (invoice, page.locator(".privacy"), page.locator(".try-demo button"), page.locator(".site-register")):
                expect(control).to_be_in_viewport(ratio=0.99)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator(".site-login")).to_be_visible()
        expect(page.locator(".site-login")).to_have_attribute("href", "/login?lang=" + lang)
        tour = page.locator(".workspace-tour")
        headings = tour.get_by_role("heading").all_inner_texts()
        assert len(headings) == len(topics[lang]) + 1
        for index, topic in enumerate(topics[lang]):
            assert topic.casefold() in headings[index].casefold()
        for feature in {"de": ("Belege", "Mahnungen", "Kundendaten"), "fr": ("justificatifs", "rappels", "clients"),
                        "it": ("ricevute", "solleciti", "clienti"), "en": ("receipts", "reminders", "client details")}[lang]:
            expect(page.locator("main")).to_contain_text(feature, ignore_case=True)
        expect(tour).to_contain_text("Excel")
        expect(tour.get_by_role("link", name="API")).to_have_attribute("href", "/api-docs?lang=" + lang)
        expect(page.locator(".account-invite a[href^='/register']")).to_have_attribute("href", "/register?lang=" + lang)
    page.locator(".site-register").click()
    page.wait_for_url("**/register?lang=en")
    expect(page.locator("input[name=company]")).to_be_visible()
    page.go_back()
    page.locator(".site-footer .docs-link").click()
    page.wait_for_url("**/api-docs?lang=en")
    expect(page.locator(".api-docs h1")).to_contain_text("Invoice API")
    page.locator(".site-login").click()
    expect(page.locator("input[name=email]")).to_be_visible()
    assert page.evaluate("sessionStorage.length + localStorage.length") == 0


@pytest.mark.parametrize("width", [1440, 375])
def test_ephemeral_invoice_download(page, live_url, width):
    errors, paths = [], []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda request: paths.append(urlsplit(request.url).path))
    page.set_viewport_size({"width": width, "height": 850})
    page.set_default_timeout(6000)
    page.goto(live_url + "/?lang=en")
    expect(page.get_by_role("heading", level=1)).to_have_text("Run your business in one place.", use_inner_text=True)
    expect(page.locator(".privacy")).to_contain_text("No account needed")
    expect(page.locator(".site-header a[href^='/login']")).to_be_visible()
    expect(page.locator(".site-footer a[href^='/api-docs']")).to_be_visible()
    page.get_by_role("link", name="Create a free invoice").click()
    expect(page.locator(".invoice-document")).to_be_attached()
    business = page.get_by_label("Your business", exact=True)
    customer = page.get_by_label("Customer name", exact=True)
    business.fill("Nord Studio")
    customer.fill("Café Lausanne")
    page.get_by_label("Item name 1").fill("Workshop")
    page.get_by_label("Quantity 1").fill("2")
    page.get_by_label("Unit price 1").fill("220,25")
    page.locator('input[type=date]').first.fill("2026-04-12")
    formats = page.locator(".formats select")
    formats.nth(0).select_option("it")
    formats.nth(1).select_option("EUR")
    formats.nth(2).select_option("yyyy-mm-dd")
    expect(page.locator(".sum-total")).to_contain_text("EUR 440.50")
    if width < 800:
        page.get_by_role("button", name="Preview", exact=True).click()
    document = page.locator(".invoice-document")
    for value in ("Fattura", "EUR", "440.50", "2026-04-12", "Café Lausanne"):
        expect(document).to_contain_text(value)
    with page.expect_download(timeout=18000) as pending:
        page.get_by_role("button", name="Download PDF", exact=True).click()
    download = pending.value
    assert download.suggested_filename == "0001.pdf"
    text = PdfReader(download.path()).pages[0].extract_text()
    for value in ("Fattura", "Nord Studio", "Café Lausanne", "Workshop", "2026-04-12", "440.50", "EUR"):
        assert value in text
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    page.reload()
    expect(business).to_have_value("")
    expect(customer).to_have_value("")
    expect(formats.nth(1)).to_have_value("CHF")
    assert "/free/preview" in paths and "/free/pdf" in paths
    assert not [p for p in paths if p.startswith(("/api/", "/invoices/"))]
    assert not errors


def test_start_over_removes_previous_preview_even_offline(page, live_url):
    page.goto(live_url + "/free?lang=en")
    sender = page.get_by_label("Your business", exact=True)
    sender.fill("Old private sender")
    paper = page.locator(".paper-content")
    expect(paper).to_contain_text("Old private sender")
    page.route("**/free/preview", lambda route: route.abort())
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/free/preview")):
        page.get_by_role("button", name="Start over", exact=True).click()
    expect(sender).to_have_value("")
    expect(paper).not_to_contain_text("Old private sender")
    page.unroute("**/free/preview")
    sender.fill("New sender")
    expect(paper).to_contain_text("New sender")
    expect(paper).not_to_contain_text("Old private sender")


def test_guest_switches_language_without_losing_edits(page, live_url):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.set_viewport_size({"width": 320, "height": 780})
    page.set_default_timeout(6000)
    page.goto(live_url + "/free?lang=en")
    page.get_by_label("Your business", exact=True).fill("Nord Studio")
    page.get_by_label("Item name 1").fill("Photo")
    page.get_by_label("Unit price 1").fill("10")
    page.get_by_role("button", name="Design", exact=True).click()
    page.get_by_label("Hex color").fill("#0451ad")
    expect(page.get_by_label("Custom color")).to_have_value("#0451ad")
    page.get_by_role("button", name="Details", exact=True).click()
    for language, title in [("fr", "Facture"), ("de", "Rechnung"), ("it", "Fattura"), ("en", "Invoice")]:
        page.locator(".site-lang select").select_option(language)
        expect(page.locator("html")).to_have_attribute("lang", language)
        expect(page.locator(".invoice-document")).to_contain_text(title)
        expect(page.locator(".guest-people input").first).to_have_value("Nord Studio")
        expect(page.locator(".line-name")).to_have_value("Photo")
        expect(page.locator(".sum-total")).to_contain_text("10")
        assert page.evaluate("""() => [...document.querySelectorAll('.topbar,.edit-body,.mast-inner')]
          .every(el => el.scrollWidth <= el.clientWidth + 1)""")
        assert page.evaluate("""() => document.querySelector('.intro p').getBoundingClientRect().top >=
            document.querySelector('.intro h1').getBoundingClientRect().bottom""")
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Start over", exact=True).click()
    expect(page.get_by_label("Your business", exact=True)).to_have_value("")
    expect(page.locator(".line-name")).to_have_value("")
    expect(page.locator(".invoice-document")).not_to_contain_text("Nord Studio")
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    assert not errors


def test_free_editor_reports_one_edit_without_field_values(page, live_url):
    signals = []
    page.on("request", lambda req: signals.append(req) if req.url.endswith("/presence") else None)
    page.goto(live_url + "/free?lang=en")
    sender = page.get_by_label("Your business", exact=True)
    with page.expect_response(lambda resp: resp.url.endswith("/presence") and
                              resp.request.headers.get("x-joju-editing") == "1") as edited:
        sender.fill("Confidential Company")
    assert edited.value.status == 204
    page.get_by_label("Customer name", exact=True).fill("Private Customer")
    page.get_by_label("Item name 1").fill("Private Item")
    expect(page.locator(".invoice-document")).to_contain_text("Private Item")
    assert len([r for r in signals if r.headers.get("x-joju-opened")]) == 1
    assert len([r for r in signals if r.headers.get("x-joju-editing")]) == 1
    for r in signals:
        assert set(r.post_data_json) == {"area", "page", "visible"}
        assert r.post_data_json["area"] == "free"
        assert {"cookie", "referer"}.isdisjoint(r.all_headers())
        assert "Confidential" not in r.post_data and "Private" not in r.post_data


def test_guest_logo_only_sent_on_download(page, live_url):
    previews = []
    page.on("request", lambda req: previews.append(req.post_data_json) if req.url.endswith("/free/preview") else None)
    page.set_default_timeout(6000)
    page.goto(live_url + "/free?lang=en")
    page.get_by_label("Your business", exact=True).fill("Alpine Studio")
    brand = page.locator(".invoice-document .doc-brand")
    expect(brand).to_have_text("Alpine Studio")
    page.get_by_label("Customer name", exact=True).fill("Client AG")
    page.get_by_label("Item name 1").fill("Branding")
    page.get_by_label("Unit price 1").fill("1200")
    page.get_by_role("button", name="Design", exact=True).click()
    logo = BytesIO()
    Image.new("RGB", (130, 40), "green").save(logo, "PNG")
    page.get_by_label("Logo", exact=True).set_input_files({
        "name": "private.png", "mimeType": "image/png", "buffer": logo.getvalue()
    })
    page.get_by_role("combobox", name="Position", exact=True).select_option("above")
    preview = page.locator(".doc-logo-above [data-local-logo]")
    expect(preview).to_be_visible()
    expect(page.locator(".design .sender-brand")).to_have_text("Alpine Studio")
    name = brand.locator(".doc-business-name")
    expect(name).to_have_text("Alpine Studio")
    assert name.bounding_box()["y"] > preview.bounding_box()["y"] + preview.bounding_box()["height"]
    assert preview.get_attribute("src").startswith("blob:")
    assert len(previews) and all(not row["business"]["logo"] for row in previews)
    with page.expect_download(timeout=18000) as result:
        page.get_by_role("button", name="Download PDF").click()
    printed = PdfReader(result.value.path()).pages[0]
    assert len(printed.images) == 1 and printed.extract_text().count("Alpine Studio") == 1
    page.get_by_role("combobox", name="Position", exact=True).select_option("right")
    expect(page.locator(".doc-logo-right [data-local-logo]")).to_be_visible()
    expect(name).to_have_text("Alpine Studio")
    expect(name).to_have_css("text-align", "right")
    page.locator(".design").get_by_role("button", name="Remove", exact=True).click()
    expect(page.locator(".doc-logo-left .doc-business-name")).to_have_text("Alpine Studio")
    expect(page.locator(".design .sender-brand")).to_be_hidden()
    page.get_by_role("button", name="Start over").click()
    expect(page.locator(".invoice-document .doc-brand img")).to_have_count(0)


def test_guest_mobile_company_name_after_logo_upload(page, live_url):
    page.set_viewport_size({"width": 320, "height": 760})
    page.goto(live_url + "/free?lang=de")
    tabs = page.locator(".mode-switch button")
    tabs.nth(1).click()
    logo = BytesIO()
    Image.new("RGB", (48, 48), "green").save(logo, "PNG")
    page.get_by_label("Logo", exact=True).set_input_files({
        "name": "symbol.png", "mimeType": "image/png", "buffer": logo.getvalue()
    })
    expect(page.locator(".sender-brand img")).to_be_visible()
    tabs.first.click()
    page.get_by_label("Deine Firma", exact=True).fill("Berg & Tal GmbH")
    tabs.nth(1).click()
    expect(page.locator(".sender-brand strong")).to_have_text("Berg & Tal GmbH")
    assert page.locator(".design .file-row").evaluate("row => row.scrollWidth <= row.clientWidth + 1")
    tabs.last.click()
    expect(page.locator(".doc-brand img + .doc-business-name")).to_have_text("Berg & Tal GmbH")


def test_guest_errors_follow_interface_language(page, live_url):
    page.set_default_timeout(6000)
    page.goto(live_url + "/free?lang=fr")
    page.locator(".formats select").first.select_option("de")
    page.locator(".download").click()
    expect(page.locator(".editor-error")).to_contain_text("Indiquez le numéro de facture")
    page.locator(".row-grid [inputmode=decimal]").last.fill("-4")
    expect(page.locator(".preview-alert")).to_contain_text("Prix")
    expect(page.locator(".preview-alert")).to_contain_text("Saisissez zéro ou un nombre positif")
