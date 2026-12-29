"""Exercise the published email workflows without an external mailbox or network."""

import json
import os
import re
import shutil
import subprocess
import sys
from threading import Thread

import pytest
from werkzeug.serving import make_server

from app.api_examples import example_source
from app.workspace_api import PREFIX
from test_backend import app, issue, register  # noqa: F401
from test_company_delivery import ADDRESS, connect, smtp  # noqa: F401
from test_workspace_api import permit


def test_delivery_guide_visible_and_copyable(page, hosted_origin, live_url):
    page.add_init_script("""Object.defineProperty(navigator, 'clipboard',
      {value: {writeText: async text => { window.copiedExample = text }}})""")
    for code, width, title in [
        ("en", 1400, "Send an invoice"), ("de", 320, "Rechnung senden"),
        ("fr", 390, "Envoyer une facture"), ("it", 768, "Inviare una fattura"),
    ]:
        page.set_viewport_size({"width": width, "height": 800})
        page.goto(f"{live_url}/api-docs?lang={code}")
        page.locator('.api-index a[href="#send-invoice"]').click()
        assert page.locator("#send-invoice h2").inner_text() == title
        assert page.locator('#send-invoice a[href="/settings/email"]').is_visible()
        assert page.locator('#send-invoice a[href="/api-docs/delivery.md"]').is_visible()
        assert page.locator("#send-invoice .api-header").first.text_content() == (
            "GET /api/workspace/v1/invoices/{id}/delivery")
        page.locator("#delivery-examples summary").click()
        for tab, ext in [("powershell", "ps1"), ("python", "py")]:
            page.locator(f'[data-shell="delivery-{tab}"]').click()
            page.locator("[data-copy-delivery]").click()
            source = example_source(f"delivery.{ext}").strip()
            expected = source.replace("https://joju.invalid", os.environ["PUBLIC_URL"])
            assert page.evaluate("window.copiedExample") == expected
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator("#curl").is_visible()


def test_public_delivery_markdown_requests_and_retry(app, smtp):
    app.config["PUBLIC_URL"] = "https://billing.example.org"
    client = app.test_client()
    guide = client.get("/api-docs/delivery.md")
    assert guide.status_code == 200 and guide.mimetype == "text/markdown"
    assert "https://billing.example.org/api-docs/workspace.json" in guide.headers["Link"]
    assert "https://billing.example.org/api-docs/delivery.md" in client.get("/llms.txt").text
    assert "https://billing.example.org/api-docs/delivery.md" in client.get("/api-docs/invoices.md").text
    requests = re.findall(r"```http\n(.*?)\n```", guide.text.replace("\r\n", "\n"), re.S)
    assert len(requests) == 2
    owner = register(app)
    assert connect(owner).status_code == 303
    auth, _ = permit(owner)
    path, doc = issue(owner)
    route = PREFIX + path[4:] + "/delivery"
    options = client.get(route, headers=auth).json

    def post(example):
        head, body = example.split("\n\n", 1)
        start, *lines = head.splitlines()
        method, url, _ = start.split()
        headers = dict(line.split(": ", 1) for line in lines)
        assert method == "POST" and headers.pop("Host") == "billing.example.org"
        assert headers["Authorization"] == "Bearer <WORKSPACE_KEY>"
        headers["Authorization"] = auth["Authorization"]
        data = json.loads(body)
        data.update(version=options["version"], sender=ADDRESS)
        response = client.post(url.replace("/42/", f'/{doc["id"]}/'), headers=headers, json=data)
        assert response.status_code == 200, response.json
        return response.json

    preview = post(requests[0])
    assert not smtp.messages and preview["attachments"][0]["content_type"] == "application/pdf"
    result = post(requests[1])
    assert result["status"] == "accepted" and result["recipient"] == preview["recipient"]
    assert post(requests[1]) == result and len(smtp.messages) == 1
    history = client.get(PREFIX + f'/email/deliveries?invoice_id={doc["id"]}', headers=auth)
    assert history.json == {"items": [result], "next_after_id": None}


@pytest.mark.parametrize("shell", ["python", "powershell", "pwsh"])
def test_delivery_scripts_review_send_and_stop_on_previous_attempt(app, smtp, shell, tmp_path):
    program = sys.executable if shell == "python" else shutil.which(shell)
    if not program:
        pytest.skip(f"{shell} unavailable")
    owner = register(app)
    assert connect(owner).status_code == 303
    auth, _ = permit(owner)
    secret = auth["Authorization"].removeprefix("Bearer ")
    _, doc = issue(owner)
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env.update(NO_PROXY="*", no_proxy="*", PYTHONUTF8="1")
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        name = "delivery.py" if shell == "python" else "delivery.ps1"
        script = example_source(name).replace("https://joju.invalid", origin)
        assert origin in script and "https://" not in script
        # CI has no interactive terminal. Simulate secure input on stdin only.
        if shell == "python":
            assert 'getpass("Joju workspace key: ")' in script
            command = [program, "-c", "import getpass\ngetpass.getpass = input\n" + script]
        else:
            prompts = """
function Read-Host {
    param([string]$Prompt, [switch]$AsSecureString)
    if ($AsSecureString) {
        return ConvertTo-SecureString -String ([Console]::ReadLine()) -AsPlainText -Force
    }
    return [Console]::ReadLine()
}
"""
            command = [program, "-NoProfile", "-NonInteractive", "-Command", prompts + script]
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for answer, count in [("", 0), ("SEND", 1), ("SEND", 1)]:
                values = [str(doc["id"]), secret, "", "other@example.test", answer, ""]
                run = subprocess.run(command, cwd=tmp_path, input="\n".join(values), text=True,
                                     capture_output=True, timeout=45, env=env, errors="replace")
                assert secret not in run.stdout + run.stderr
                assert run.returncode == 0, run.stderr
                assert "other@example.test" in run.stdout and "application/pdf" in run.stdout
                assert len(smtp.messages) == count
            assert smtp.messages[0]["To"] == "other@example.test"
            assert smtp.messages[0]["From"].addresses[0].addr_spec == ADDRESS
        finally:
            server.shutdown()
            thread.join()
