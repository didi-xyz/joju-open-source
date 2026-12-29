"""Exercise the literal HTTP examples from the public Markdown guide offline."""
import json
from pathlib import Path
import re

from app import create_app
from app.public_api_schema import invoice_api_schema
from test_integrations import application, new_key, register  # noqa: F401


def test_public_markdown_guide_without_workspace():
    app = create_app({"TESTING": True, "PUBLIC_URL": "https://billing.example.org", "SQLALCHEMY_DATABASE_URI": "sqlite://",
                      "RATELIMIT_ENABLED": False})
    client = app.test_client()
    guide = client.get("/api-docs/invoices.md")
    assert guide.status_code == 200 and guide.mimetype == "text/markdown"
    template = Path(app.root_path, "templates", "invoice_api.md").read_bytes()
    assert guide.data == template.replace(b"joju.invalid", b"billing.example.org")
    assert "(https://billing.example.org/openapi.json)" in guide.text
    assert "(https://billing.example.org/api-docs/invoices.md)" in client.get("/llms.txt").text
    assert 'href="/api-docs/invoices.md"' in client.get("/api-docs", follow_redirects=True).text


def test_agent_guide_draft_and_download(application):
    guide = Path(application.root_path, "templates", "invoice_api.md").read_text(encoding="utf-8")
    snippets = re.findall(r"```http\n(.*?)\n```", guide, flags=re.DOTALL)
    assert len(snippets) == 3
    spec = invoice_api_schema()
    owner = register(application)
    key, _ = new_key(owner)
    other, _ = new_key(owner)
    client = application.test_client()

    def parse(snippet):
        head, _, body = snippet.partition("\n\n")
        first, *lines = head.splitlines()
        method, path, version = first.split()
        assert version == "HTTP/1.1"
        operation = spec["paths"][path][method.lower()]
        headers = dict(line.split(": ", 1) for line in lines)
        assert headers.pop("Host") == "joju.invalid"
        assert headers.pop("Authorization") == "Bearer $JOJU_API_KEY"
        headers["Authorization"] = "Bearer " + key
        return path, headers, body, operation

    path, headers, body, create = parse(snippets[0])
    assert json.loads(body) == create["requestBody"]["content"]["application/json"]["example"]
    assert headers["Idempotency-Key"] == create["parameters"][0]["example"]
    draft = client.post(path, headers=headers, data=body)
    assert draft.status_code == 201 and draft.json["state"] == "draft"
    assert draft.json["totals"]["total"] == "259.44"
    retry = client.post(path, headers=headers, data=body)
    assert retry.status_code == 200 and retry.json["id"] == draft.json["id"]

    for snippet, link in zip(snippets[1:], (draft.headers["Location"], draft.json["pdf_url"])):
        route, headers, body, operation = parse(snippet)
        assert not body and route.format(id=draft.json["id"]) == link
        assert client.get(link, headers={"Authorization": "Bearer " + other}).status_code == 404
        response = client.get(link, headers=headers)
        assert response.status_code == 200
        assert response.mimetype in operation["responses"]["200"]["content"]
        if response.is_json:
            assert response.json["totals"]["balance"] == "259.44"
        else:
            assert response.data.startswith(b"%PDF-")
