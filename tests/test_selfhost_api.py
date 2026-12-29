"""Documentation and downloadable clients must target only the configured instance."""
import json
from pathlib import Path
import re

import pytest

from app import create_app
from app.api_examples import DIRECTORY, DOWNLOADS, example_source

ORIGIN = "https://billing.example.test:8443"


@pytest.fixture
def instance():
    return create_app({"TESTING": True, "PUBLIC_URL": ORIGIN, "RATELIMIT_ENABLED": False,
                       "SQLALCHEMY_DATABASE_URI": "sqlite://"})


def test_checkout_and_offline_examples_have_no_live_api_target():
    root = Path(__file__).resolve().parents[1]
    examples = [root / "docs/API.md", *root.glob("app/templates/*_api.md"),
                *root.glob("docs/*CONNECTORS.md"), root / "docs/STORE_ORDERS.md",
                root / "docs/RECEIPT_INBOX.md", *(DIRECTORY / name for name in DOWNLOADS)]
    # Allow external documentation and provider APIs, never a live Joju API destination.
    api = re.compile(r"https?://[\w.:-]+(?=/(?:api/(?:v1|workspace|sandbox|connection|oauth)|mcp\b))")
    for example in examples:
        text = example.read_text(encoding="utf-8")
        assert set(api.findall(text)) <= {"https://joju.invalid"}, example
        assert set(re.findall(r"^Host:\s*(\S+)", text, re.M)) <= {"joju.invalid"}, example
    for path in DOWNLOADS:
        assert example_source(path) == (DIRECTORY / path).read_text(encoding="utf-8")


def test_reference_and_schema_origins(instance):
    client = instance.test_client()
    for path, prefix in (("/openapi.json", ""), ("/api-docs/workspace.json", "/api/workspace/v1")):
        response = client.get(path, base_url="https://untrusted.example")
        assert response.json["servers"] == [{"url": ORIGIN + prefix}]
        assert "joju.invalid" not in response.text and "untrusted.example" not in response.text
    oauth = response.json["components"]["securitySchemes"]["partnerOAuth"]["flows"]["authorizationCode"]
    assert oauth["authorizationUrl"] == ORIGIN + "/api/oauth/authorize"
    assert oauth["tokenUrl"] == ORIGIN + "/api/oauth/token"
    for lang in ("en", "fr", "it", "de"):
        docs = client.get("/api-docs?lang=" + lang, base_url="https://untrusted.example")
        assert docs.status_code == 200
        for path in ("/openapi.json", "/api/v1/invoices", "/api/sandbox", "/mcp", "/api/oauth/token"):
            assert ORIGIN + path in docs.text
        assert "joju.invalid" not in docs.text
        assert "untrusted.example" not in docs.text
        recipes = client.get("/automation-recipes?lang=" + lang)
        assert ORIGIN + "/api/v1/assistant/records/" in recipes.text


def test_downloads_target_own_instance_only(instance):
    client = instance.test_client()
    for path in sorted(DOWNLOADS):
        raw = (DIRECTORY / path).read_text(encoding="utf-8")
        response = client.get("/static/api/" + path, base_url="https://untrusted.example")
        assert response.status_code == 200
        assert response.cache_control.no_store
        assert response.text == raw.replace("joju.invalid", "billing.example.test:8443")
        if path.endswith(".py"):
            compile(response.text, path, "exec")
        if path.endswith(".json"):
            json.loads(response.text)
        if path != "verify_webhook.py":
            assert "billing.example.test:8443" in response.text
    assert client.get("/static/api/camt-example.xml").status_code == 200
    assert client.get("/static/api/../api_explorer.js").status_code == 404


def test_malformed_origins_cannot_become_executable_code(instance):
    client = instance.test_client()
    for origin in ("https://host.test/'$HOME", "http://host.test", "https://host.test:99999"):
        instance.config["PUBLIC_URL"] = origin
        assert client.get("/static/api/quickstart.sh").status_code == 503
    instance.config["PUBLIC_URL"] = ORIGIN
    assert client.get("/static/api/quickstart.sh").status_code == 200
