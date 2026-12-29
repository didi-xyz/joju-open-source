"""Crawlers and visitors must see the same public tools without workspace access."""
import json
import re
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import pytest
from playwright.sync_api import expect

from app import create_app


@pytest.fixture(scope="module")
def visitor():
    # No tables. The public site and samples must work without reading a company record.
    return create_app({"TESTING": True, "PUBLIC_URL": "https://billing.example.org", "SQLALCHEMY_DATABASE_URI": "sqlite://",
                       "RATELIMIT_ENABLED": False}).test_client()


def test_sitemap_and_crawl_policy(visitor):
    policy = visitor.get("/robots.txt")
    assert policy.mimetype == "text/plain"
    rules = RobotFileParser()
    rules.parse(policy.text.splitlines())
    assert rules.site_maps() == ["https://billing.example.org/sitemap.xml"]
    sitemap = visitor.get("/sitemap.xml")
    assert sitemap.mimetype == "application/xml"
    root = ElementTree.fromstring(sitemap.data)
    urls = [node.text for node in root.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    langs = ("de", "fr", "it", "en")
    paths = ("/", "/free", "/vat-calculator", "/qr-invoice", "/payment-reminder", "/api-docs",
             "/receipt-inbox", "/automation-recipes", "/work-report")
    expected = {
        path: {lang: f"https://billing.example.org/{lang}/" if path == "/" else f"https://billing.example.org{path}?lang={lang}"
               for lang in langs}
        for path in paths
    }
    assert sorted(urls) == sorted(url for variants in expected.values() for url in variants.values())
    for entry in root:
        url = entry.find("{*}loc").text
        variants = next(group for group in expected.values() if url in group.values())
        alternates = {node.attrib["hreflang"]: node.attrib["href"]
                      for node in entry.findall("{http://www.w3.org/1999/xhtml}link")}
        assert alternates == {**variants, "x-default": variants["de"]}
    for agent in ("Googlebot", "bingbot", "OAI-SearchBot"):
        for url in urls + ["https://billing.example.org/openapi.json", "https://billing.example.org/static/public.css"]:
            assert rules.can_fetch(agent, url)
        for path in ("/shared/token", "/admin/", "/api/v1/invoices"):
            assert not rules.can_fetch(agent, "https://billing.example.org" + path)
    titles = set()
    for url in urls:
        response = visitor.get(url, headers={"User-Agent": "OAI-SearchBot"})
        assert response.status_code == 200, url
        assert "X-Robots-Tag" not in response.headers
        head = response.text.split("</head>")[0]
        variants = next(group for group in expected.values() if url in group.values())
        lang = next(code for code, value in variants.items() if value == url)
        assert f'<html lang="{lang}"' in head
        assert re.findall(r'<link rel="canonical" href="([^"]+)"', head) == [url]
        assert f'<link rel="alternate" hreflang="x-default" href="{variants["de"]}">' in head
        for code in langs:
            assert f'hreflang="{code}" href="{variants[code]}"' in head
        schema = json.loads(head.split('type="application/ld+json">')[1].split("</script>")[0])
        page = schema["@graph"][-1]
        assert page["url"] == url and page["inLanguage"] == lang and page["description"].strip()
        titles.add(page["name"])
    assert len(titles) == len(urls)


@pytest.mark.parametrize("accept,lang", [
    ("", "de"), ("es-ES,*;q=0.5", "de"), ("de-CH", "de"), ("fr-CH,de;q=0.5", "fr"),
    ("it-CH,en;q=0.3", "it"), ("en-US", "en"), ("en;q=0.2,fr;q=0.9", "fr"),
])
def test_german_default_and_browser_preferences(visitor, accept, lang):
    headers = {"Accept-Language": accept} if accept else {}
    entry = visitor.get("/", headers=headers)
    assert entry.status_code == 302 and entry.location == f"/{lang}/"
    assert "Accept-Language" in entry.vary and entry.cache_control.no_store
    page = visitor.get(entry.location, headers=headers)
    assert entry.headers["Referrer-Policy"] == "origin"
    assert page.status_code == 200
    assert page.headers["Referrer-Policy"] == "same-origin"
    assert page.headers["Content-Language"] == lang
    assert "Accept-Language" not in page.vary
    assert f'<html lang="{lang}">' in page.text
    assert f'rel="canonical" href="https://billing.example.org/{lang}/"' in page.text
    for code in ("de", "fr", "it", "en"):
        assert f'<a lang="{code}" hreflang="{code}" href="/{code}/"' in page.text


@pytest.mark.parametrize("code", ["de", "fr", "it", "en"])
def test_fixed_homepages_and_old_links(visitor, code):
    different = "en" if code != "en" else "it"
    for path in (f"/{code}/", f"/{code}/?lang={different}", f"/?lang={code}"):
        response = visitor.get(path, headers={"Accept-Language": different})
        if path != f"/{code}/":
            assert response.status_code == 308 and response.location == f"/{code}/"
            response = visitor.get(response.location, headers={"Accept-Language": different})
        assert response.status_code == 200
        assert response.headers["Content-Language"] == code
        assert f'<html lang="{code}">' in response.text
        assert f'rel="canonical" href="https://billing.example.org/{code}/"' in response.text
        assert f'property="og:url" content="https://billing.example.org/{code}/"' in response.text
    assert visitor.get("/es/").status_code == 404


@pytest.mark.parametrize("path", ["/free", "/qr-invoice", "/vat-calculator", "/work-report",
                                  "/payment-reminder", "/api-docs", "/automation-recipes", "/receipt-inbox"])
def test_neutral_tool_links_resolve_to_one_sitemap_url(visitor, path):
    entry = visitor.get(path, headers={"Accept-Language": "fr-CH"})
    assert entry.status_code == 302 and "Accept-Language" in entry.vary
    assert entry.location == f"{path}?lang=fr"
    assert visitor.head(path).location == f"{path}?lang=de"
    page = visitor.get(entry.location, headers={"Accept-Language": "it"})
    assert page.status_code == 200 and page.headers["Content-Language"] == "fr"
    assert f'rel="canonical" href="https://billing.example.org{entry.location}"' in page.text


@pytest.mark.parametrize("path,code,target,canonical", [
    ("/?lang=it&utm_source=github", 308, "/it/?utm_source=github", "/it/"),
    ("/fr/?lang=de&lang=en", 308, "/fr/", "/fr/"),
    ("/?lang=unknown", 302, "/de/", "/de/"),
    ("/free?qr=1", 302, "/free?lang=de&qr=1", "/free?lang=de"),
    ("/free?lang=fr&lang=it&qr=1", 308, "/free?lang=fr&qr=1", "/free?lang=fr"),
])
def test_aliases_preserve_options_without_polluting_canonicals(visitor, path, code, target, canonical):
    for method in (visitor.get, visitor.head):
        entry = method(path)
        assert entry.status_code == code and entry.location == target
    page = visitor.get(target)
    assert page.status_code == 200
    assert f'rel="canonical" href="https://billing.example.org{canonical}"' in page.text


def test_discovery_files_and_internal_links(visitor):
    resources = visitor.get("/llms.txt")
    assert resources.mimetype == "text/plain" and resources.text.startswith("# Joju")
    home = visitor.get("/de/").text
    assert "(https://billing.example.org/de/)" in resources.text
    tools = home.split('<nav class="tool-links"', 1)[1].split("</nav>", 1)[0]
    for path in ("/qr-invoice", "/vat-calculator", "/payment-reminder", "/work-report"):
        assert f'href="{path}?lang=de"' in tools
    for path in ("/qr-invoice", "/vat-calculator", "/payment-reminder", "/free", "/api-docs", "/work-report"):
        assert f'href="{path}?lang=de"' in home
        assert f"(https://billing.example.org{path}?lang=de)" in resources.text
    assert "https://billing.example.org/openapi.json" in resources.text
    assert 'href="/openapi.json"' in visitor.get("/api-docs", follow_redirects=True).text
    for path in ("/api-docs/workspace.json", "/api-docs/agents.md", "/api-docs/connectors/payments.md"):
        response = visitor.get(path)
        assert response.status_code == 200 and "X-Robots-Tag" not in response.headers
    schema = visitor.get("/openapi.json").get_json()
    assert schema["openapi"].startswith("3.1") and schema["security"]
    assert schema["servers"][0]["url"].startswith("https://billing.example.org")
    for path in ("/login", "/register", "/dashboard", "/api/v1/invoices", "/missing"):
        assert "noindex" in visitor.get(path).headers["X-Robots-Tag"]


def test_public_download_is_a_sample(visitor):
    pdf = visitor.get("/qr-invoice/example.pdf?lang=it")
    assert pdf.status_code == 200 and pdf.mimetype == "application/pdf"
    assert pdf.data.startswith(b"%PDF-") and "joju-qr-example-it.pdf" in pdf.headers["Content-Disposition"]
    assert "noindex" in pdf.headers["X-Robots-Tag"]


def test_sample_starts_a_fresh_guest_invoice(page, live_url):
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(live_url + "/qr-invoice?lang=de")
    expect(page.locator(".qr-paper .invoice-document")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator(".site-lang select").select_option("fr")
    expect(page).to_have_url(live_url + "/qr-invoice?lang=fr")
    page.locator(".qr-intro .primary").click()
    expect(page).to_have_url(live_url + "/free?lang=fr&qr=1")
    expect(page.locator('input[x-model="d.business.iban"]')).to_be_visible()
    expect(page.locator('input[x-model="d.business.iban"]')).to_have_value("")
    expect(page.locator('input[x-model="d.branding.swiss_qr"]')).to_be_checked()
    assert "Alp Studio" not in page.content()
    page.goto(live_url + "/free?lang=fr")
    expect(page.locator('input[x-model="d.branding.swiss_qr"]')).not_to_be_checked()


def test_clean_tool_links_and_source_categories(page, hosted_origin, live_url):
    page.set_viewport_size({"width": 320, "height": 720})
    page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {value: {
        writeText: async text => { window.copied = text }
    }})""")
    for path, lang, source, expected in (
        ("qr-invoice", "de", "chatgpt.com", "ai"),
        ("vat-calculator", "fr", "partner", "pa"),
        ("payment-reminder", "it", "joju-share", "sh"),
        ("qr-invoice", "en", "linkedin", "li"),
        ("payment-reminder", "de", "community", "co"),
        ("work-report", "de", "github", "gh"),
        ("vat-calculator", "de", "arbitrary", None),
    ):
        with page.expect_request("**/presence") as signal:
            page.goto(f"{live_url}/{path}?lang={lang}&utm_source={source}&private=secret#secret")
        assert signal.value.headers.get("x-joju-source") == expected
        assert "secret" not in str(signal.value.headers) + signal.value.post_data
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        button = page.locator(".tool-share button")
        button.click()
        assert page.evaluate("window.copied") == f"https://billing.example.org/{path}?lang={lang}&utm_source=joju-share"
    page.evaluate("() => { navigator.clipboard.writeText = async () => { throw new Error('blocked') } }")
    button.click()
    expect(page.locator(".tool-share input")).to_be_visible()
    assert "secret" not in page.locator(".tool-share input").input_value()


def test_independent_public_links_ignore_request_host():
    origin = "https://books.example.org"
    client = create_app({"TESTING": True, "PUBLIC_URL": origin, "RATELIMIT_ENABLED": False,
                         "SQLALCHEMY_DATABASE_URI": "sqlite://"}).test_client()
    for path in ("/robots.txt", "/sitemap.xml", "/llms.txt", "/en/", "/qr-invoice?lang=it",
                 "/api-docs/agents.md", "/api-docs/invoices.md", "/api-docs/delivery.md",
                 "/api-docs/connectors/receipts.md", "/api-docs/connectors/payments.md",
                 "/api-docs/connectors/orders.md", "/api-docs/connectors/files.md"):
        page = client.get(path, base_url="https://other.example.test")
        assert page.status_code == 200 and origin in page.text
        assert "joju.invalid" not in page.text and "other.example.test" not in page.text


def test_unconfigured_instance_downloads_cannot_target_real_service():
    site = create_app({"TESTING": True, "PUBLIC_URL": "", "RATELIMIT_ENABLED": False})
    client = site.test_client()
    page = client.get("/en/", base_url="https://untrusted.example")
    assert "\u00b7 Joju</title>" in page.text and "\u00a9 Joju</a>" in page.text
    assert "untrusted.example" not in page.text
    for path in ("/openapi.json", "/static/api/flows/invoice.py", "/api-docs/invoices.md"):
        response = client.get(path)
        assert response.status_code == 200
        assert "joju.invalid" in response.text and "billing.example.org" not in response.text
