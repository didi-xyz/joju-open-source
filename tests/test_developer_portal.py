"""Public portal searches use the published contracts and never a company credential."""
from datetime import timedelta
from html import unescape
import json
import re

import pytest
from playwright.sync_api import expect

from app.i18n import business_today
from app.static.api.verify_webhook import verify_webhook
from app.webhook_events import EVENTS, TEST
from app.webhook_transport import new_secret, sign_headers
from test_assistant import grant
from test_integrations import INVOICES, application, headers, new_key, register  # noqa: F401


def test_documented_webhook_payload_and_verifier(application):
    client = application.test_client()
    secret = new_secret()
    for lang in ("en", "de", "fr", "it"):
        page = client.get("/api-docs?lang=" + lang)
        guide = page.text.split('<section id="webhooks">')[1].split("</section>")[0]
        assert {TEST, *EVENTS} == set(re.findall(r"<code>([a-z_]+\.[a-z_]+)</code>", guide))
        assert "verify_webhook.py" in guide
        raw = guide.split("<code>{", 1)[1].split("</code>", 1)[0]
        raw = ("{" + unescape(raw)).encode()
        payload = json.loads(raw)
        assert payload["data"] == {"id": 185, "invoice_id": 42}
        timestamp = 1730000000
        signed = sign_headers(secret, payload["id"], raw, timestamp)
        assert verify_webhook(signed, raw, secret, now=timestamp) == payload
        assert verify_webhook({k.title(): v for k, v in signed.items()}, raw, secret, now=timestamp) == payload
    for head, data, key, now in (
        (signed, raw + b"\n", secret, timestamp),
        (signed, raw, new_secret(), timestamp),
        (signed, raw, secret, timestamp + 301),
        (signed, raw, secret, timestamp - 301),
        ({}, raw, secret, timestamp),
        (sign_headers(secret, "evt_" + "9" * 32, raw, timestamp), raw, secret, timestamp),
    ):
        with pytest.raises(ValueError):
            verify_webhook(head, data, key, now=now)


def test_connector_example_and_mcp_messages(application):
    owner = register(application)
    client = application.test_client()
    rendered = client.get("/api-docs?lang=en").text
    connector = rendered.split('<section id="connectors">')[1].split("</section>")[0]
    data = json.loads(re.search(r'(\{"issue".*?})</code>', connector, re.S)[1])
    auth = headers(new_key(owner, can_issue=True)[0], order="shop-order-1042")
    created = client.post(INVOICES, headers=auth, json=data)
    assert created.status_code == 201 and created.json["state"] == "draft"
    assert client.post(INVOICES, headers=auth, json=data).json["id"] == created.json["id"]
    overdue = (business_today() - timedelta(days=4)).isoformat()
    expired = client.post(INVOICES, headers={**auth, "Idempotency-Key": "order-1043"},
                          json={**data, "issue": True, "issue_date": overdue, "due_date": overdue})
    assert expired.status_code == 201
    guide = rendered.split('<details id="mcp">')[1].split("</details>")[0]
    messages = [json.loads(raw) for raw in re.findall(r'<code>(\{"jsonrpc".*?})</code>', guide, re.S)]
    assert len(messages) == 3
    auth, _ = grant(owner, ["invoices", "reminder_drafts"])
    for i, msg in enumerate(messages):
        if i == 2:
            msg["params"]["arguments"]["data"] = {k: expired.json[k] for k in ("id", "version")}
        result = client.post("/mcp", headers=auth, json=msg).json["result"]
        assert result["isError"] is False
        value = json.loads(result["content"][0]["text"])
        if i == 2:
            assert value["action"] == "reminder" and not value["saved"]


def test_explorer_lookup_and_deep_link(page, live_url):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.add_init_script("""Object.defineProperty(navigator,'clipboard',
      {value: {writeText: async value => { window.copied = value }}})""")
    page.goto(live_url + "/api-docs?lang=en")
    results = page.locator("#api-operations")
    expect(results.locator(":scope > details")).to_have_count(6)
    assert page.locator("#api-count").inner_text().split()[0].isdigit()
    page.locator("#api-next").click()
    expect(page.locator("#api-page")).to_contain_text("2 /")
    page.locator("#api-prev").click()
    page.locator("#api-source").select_option("workspace")
    page.locator("#api-method").select_option("POST")
    page.locator("#api-search").fill("delivery/preview")
    expect(results.locator("summary")).to_have_count(1)
    results.locator("summary").click()
    expect(results.locator(".api-permission code")).to_have_text("post_invoices_invoice_id_delivery_preview")
    example = results.locator(".api-example").first
    example.get_by_role("button", name="Copy").click()
    assert page.evaluate("window.copied") == example.locator("code").text_content()
    results.get_by_text("Fields & validation", exact=True).first.click()
    expect(results.locator(".api-field-name").filter(has_text="recipient").first).to_be_visible()
    results.get_by_role("link", name="Permalink").click()
    page.reload()
    expect(results.locator(".api-operation")).to_be_visible()
    page.locator("#api-search").fill("nosuchoperation")
    expect(page.locator("#api-count")).to_contain_text("No results")
    page.locator("#api-reset").click()
    expect(page.locator("#api-source")).to_have_value("")
    page.locator("#api-source").select_option("scoped")
    page.locator("#api-search").fill("POST /api/v1/invoices")
    expect(results.locator("summary").first).to_contain_text("/api/v1/invoices")
    assert not errors


def test_partial_contract_failure_recovery_and_mobile_layout(page, live_url):
    page.set_viewport_size({"width": 320, "height": 775})
    page.emulate_media(color_scheme="dark")
    page.route("**/api-docs/workspace.json", lambda route: route.abort(), times=1)
    page.goto(live_url + "/api-docs?lang=de")
    expect(page.locator("#api-load-error")).to_be_visible()
    expect(page.locator("#api-operations summary").first).to_be_visible()
    page.locator("#api-reload").click()
    expect(page.locator("#api-load-error")).to_be_hidden()
    page.locator("#api-source").select_option("workspace")
    page.locator("#api-search").fill("rechnungen")
    page.locator("#api-operations summary").first.click()
    expect(page.locator(".api-operation")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_every_endpoint_renders_and_sample_link_only_prefills(page, hosted_origin, live_url):
    errors, calls = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda req: calls.append(req.url) if "/api/" in req.url else None)
    page.goto(live_url + "/api-docs?lang=en")
    expected = set()
    for prefix, url in [("scoped", "/openapi.json"), ("workspace", "/api-docs/workspace.json")]:
        routes = page.request.get(live_url + url).json()["paths"]
        for methods in routes.values():
            for op in methods.values():
                if "operationId" in op:
                    expected.add(f"operation-{prefix}-{op['operationId']}")
    expect(page.locator("#api-operations > details").first).to_be_visible()
    seen = page.evaluate("""async () => {
      const seen = []
      const more = document.getElementById('api-next')
      for(let i = 0; i < 100; i++) {
        const rows = document.querySelectorAll('#api-operations > details')
        // Each operation is built by its own toggle event, possibly after the next paint.
        await Promise.all(Array.from(rows, row => new Promise(resolve => {
          if (row.open) return resolve()
          row.addEventListener('toggle', resolve, {once:true})
          row.open = true
        })))
        for (const row of rows) {
          const example = row.querySelector('.api-operation .api-example code')
          if (example && example.textContent.includes('https://billing.example.org/api/')) seen.push(row.id)
        }
        if (more.disabled) break
        more.click()
      }
      return seen
    }""")
    assert set(seen) == expected and len(seen) == len(expected)
    page.locator("#api-search").fill("delivery/preview")
    page.locator("#api-operations summary").click()
    page.get_by_role("link", name="Open in sandbox").click()
    expect(page.locator("#sb-example")).to_have_value("email")
    assert not calls and not errors
