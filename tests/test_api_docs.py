"""Run the published examples against a temporary, loopback-only Joju workspace."""

from joju_mailbox import verified_post
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect
import pytest
from sqlalchemy import event
from werkzeug.serving import make_server

from app.api_examples import example_source
from app import create_app
from app.extensions import db
from app.models import Invoice

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "docs-local-only", "SMTP_HOST": None,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'example.db'}",
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False,
    })
    yield app
    with app.app_context():
        db.engine.dispose()


def test_docs_are_public_even_with_a_login_cookie(app):
    def no_sql(*args):
        pytest.fail("API documentation must not resolve the visitor or company")

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", no_sql)
    client = app.test_client()
    guide = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    assert client.get("/api-docs", follow_redirects=True, headers={"Accept-Language": "fr-CH"}).status_code == 200
    with client.session_transaction() as session:
        session["_user_id"] = "1"
        session["organization_id"] = 1
    for lang in ("en", "de", "fr", "it"):
        result = client.get("/api-docs?lang=" + lang)
        assert result.status_code == 200 and f'lang="{lang}"' in result.text
        assert "Idempotency-Key" in result.text and "Read-Host" in result.text
        assert 'id="reminders"' in result.text and "next_level" in result.text
        assert 'id="bank-imports"' in result.text and "camt-example.xml" in result.text
        for route in ("payroll/payslip.pdf", "expenses", "reports/business.xlsx", "invoices/{id}/restore"):
            assert "/api/v1/" + route in result.text
        payroll = result.text.split('<section id="payroll">')[1].split("</section>")[0]
        for field in ("vacation_rate", "holiday_rate", "thirteenth", "supplement", "reimbursement"):
            assert field in payroll and f"`{field}`" in guide
        requests = re.findall(r'({"employee_id":.*?})</code>', payroll, re.S)
        assert len(requests) == 2 and all(body in guide for body in requests)
        for action in ("preview", "confirm"):
            assert f"/api/v1/bank-imports/{action}" in result.text
        assert "reminder_fees" in result.text and "invoice-42-reminder-1" in result.text
        assert "items[].taxes" in result.text and "totals.taxes" in result.text
        assert not re.search(r"joju_[a-f0-9]{10}_[A-Za-z0-9_-]{43}", result.text)
    for path in ("quickstart.sh", "quickstart.ps1"):
        assert example_source(path).strip() in guide


def test_bookkeeper_can_read_docs_but_cannot_manage_keys(app):
    with app.app_context():
        db.create_all()
    owner, viewer = app.test_client(), app.test_client()
    verified_post(owner, "/register", data={"name": "Owner", "company": "Studio", "email": "owner@example.test",
                                 "password": "private-test-password"})
    assert 'href="/api-docs?lang=en"' in owner.get("/settings/api").text
    key = owner.post("/api/settings/keys", json={"name": "Sample integration"}).json["key"]["id"]
    invitation = owner.post("/settings/access", json={"email": "accounts@example.test"}).json
    result = verified_post(viewer, "/invite/accept", json={"token": urlsplit(invitation["link"]).fragment,
                                                "name": "Alex", "password": "test-bookkeeper"})
    assert result.location == "/statistics"
    assert viewer.get("/api-docs", follow_redirects=True).status_code == 200
    assert viewer.get("/settings/api").status_code == 403
    assert viewer.get("/api/settings/keys").status_code == 403
    assert viewer.post("/api/settings/keys", json={"name": "Blocked"}).status_code == 403
    assert viewer.delete(f"/api/settings/keys/{key}").status_code == 403
    assert viewer.post("/api/v1/invoices", json={}).status_code == 401
    assert not owner.get("/api/settings/keys").json[0]["revoked_at"]


def test_public_example_switcher_copy_and_languages(page, hosted_origin, live_url):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.add_init_script("""Object.defineProperty(navigator, 'clipboard',
      {value: {writeText: async text => { window.copiedExample = text }}})""")
    page.goto(live_url + "/api-docs?lang=en")
    for width, code in ((1440, "en"), (320, "de"), (390, "fr"), (768, "it")):
        page.set_viewport_size({"width": width, "height": 820})
        if code != "en":
            page.locator("[data-language-path]").select_option(code)
        expect(page.locator("html")).to_have_attribute("lang", code)
        expect(page.locator("h1")).to_be_visible()
        adjustments = page.locator("#payroll details").first
        adjustments.locator("summary").click()
        expect(adjustments.locator("dl")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for shell, name in (("curl", "quickstart.sh"), ("powershell", "quickstart.ps1")):
            page.locator(f"button[data-shell={shell}]").click()
            expect(page.locator(f"#{shell}")).to_be_visible()
            page.locator("[data-copy]").click()
            expected = example_source(name).strip().replace("https://joju.invalid", os.environ["PUBLIC_URL"])
            assert page.evaluate("window.copiedExample") == expected
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


def test_signed_in_phone_can_read_the_full_reminder_route(page, live_url):
    page.set_viewport_size({"width": 320, "height": 740})
    page.goto(live_url + "/login?lang=en")
    page.get_by_role("button", name="Explore demo workspace").click()
    page.wait_for_url("**/invoices/8/edit")
    path = "/api/v1/invoices/{id}/reminders/{reminder_id}/pdf"
    page.goto(live_url + "/settings/api")
    assert "GET " + path in page.locator(".keys-example code").all_text_contents()
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.goto(live_url + "/api-docs?lang=de")
    expect(page.locator(".site-header nav .btn")).to_have_text("Arbeitsbereich")
    assert path in page.locator(".api-routes code").all_text_contents()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("shell", ["bash", "powershell", "pwsh"])
def test_public_examples_on_loopback(app, tmp_path, shell):
    program = shutil.which(shell)
    if shell == "bash" and os.name == "nt":
        git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
        program = str(git_bash) if git_bash.is_file() else program
    if not program or (shell == "bash" and not shutil.which("curl")):
        pytest.skip(f"{shell} or curl unavailable")
    with app.app_context():
        db.create_all()
    client = app.test_client()
    assert verified_post(client, "/register", data={
        "name": "A", "email": "docs@example.test", "company": "Studio", "password": "test-draft-only",
    }).status_code == 302
    key = client.post("/api/settings/keys", json={"name": "loopback"}).json["secret"]
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        filename = "quickstart.sh" if shell == "bash" else "quickstart.ps1"
        source = example_source(filename)
        script = source.replace("https://joju.invalid", f"http://127.0.0.1:{server.server_port}")
        assert "https://" not in script
        if shell == "bash":
            if os.name == "nt":
                # Git Bash may resolve the Windows Store alias for python3.
                script = 'python3() { "' + Path(sys.executable).as_posix() + '" "$@"; }\n' + script
            cmd = [program, "--noprofile", "--norc", "-c", script]
        else:
            # A CI process has no interactive terminal. Simulate only the secure
            # prompt, keeping the sample's network and UTF-8 handling intact.
            prompt = """
function Read-Host {
    param([string]$Prompt, [switch]$AsSecureString)
    if (-not $AsSecureString) { throw 'Expected a hidden prompt' }
    ConvertTo-SecureString -String ([Console]::ReadLine()) -AsPlainText -Force
}
"""
            cmd = [program, "-NoProfile", "-NonInteractive", "-Command", prompt + script]
        environment = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        result = subprocess.run(cmd, cwd=tmp_path, input=key + "\n", text=True, capture_output=True,
                                env={**environment, "NO_PROXY": "*", "no_proxy": "*"}, timeout=40)
        assert key not in result.stdout + result.stderr
        assert result.returncode == 0, result.stderr
        assert "Alpine AG" in result.stdout and "259.44" in result.stdout
        with app.app_context():
            doc = Invoice.query.one()
            assert doc.state == "draft" and doc.customer["city"] == "Bern"
            assert (tmp_path / f"invoice-{doc.id}.pdf").read_bytes().startswith(b"%PDF-")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
