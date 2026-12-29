"""The exact public invoice samples must run end-to-end without a live API key."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from app.api_examples import example_source


def run_example(command, folder):
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    result = subprocess.run(command, cwd=folder, stdin=subprocess.DEVNULL, text=True,
                            capture_output=True, errors="replace", timeout=60,
                            env={**env, "NO_PROXY": "*", "no_proxy": "*"})
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.mark.parametrize(("runtime", "ext"), [
    ("python", "py"), ("node", "mjs"), ("bash", "sh"), ("php", "php"),
    ("powershell", "ps1"), ("pwsh", "ps1"), ("pwsh", "cs"),
])
def test_invoice_workflow(live_url, tmp_path, runtime, ext):
    program = sys.executable if runtime == "python" else shutil.which(runtime)
    if runtime == "bash" and os.name == "nt":
        bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
        program = str(bash) if bash.is_file() else program
    if not program:
        pytest.skip(f"{runtime} not installed")
    if runtime == "python":
        pytest.importorskip("requests")
    script = example_source(f"flows/invoice.{ext}").replace("https://joju.invalid", live_url)
    assert "https://" not in script and live_url in script
    if ext == "sh" and os.name == "nt":
        script = 'python3() { "' + Path(sys.executable).as_posix() + '" "$@"; }\n' + script
    filename = f"invoice.{ext}"
    (tmp_path / filename).write_text(script, encoding="utf-8", newline="\n")
    command = [program, filename]
    if ext == "php":
        # Portable Windows PHP distributions may ship curl disabled.
        curl = Path(program).parent / "ext" / "php_curl.dll"
        if curl.is_file():
            command = [program, "-n", "-d", f"extension_dir={curl.parent}", "-d", "extension=curl", filename]
    if ext == "ps1":
        command = [program, "-NoProfile", "-NonInteractive", "-File", filename]
    if ext == "cs":
        # PowerShell 7 includes Roslyn. Use its .NET runtime to compile without a project.
        command = [program, "-NoProfile", "-NonInteractive", "-Command", """
            $ErrorActionPreference='Stop'
            Add-Type -TypeDefinition (Get-Content -Raw invoice.cs) -ReferencedAssemblies (Get-ChildItem "$PSHOME/ref/*.dll").FullName
            [InvoiceFlow]::Main().GetAwaiter().GetResult()
        """]
    output = run_example(command, tmp_path)
    assert "PDF bytes" in output and "Sandbox: accepted, paid" in output


def test_postman_uses_separate_environments_and_no_live_secrets():
    for mode in ("sandbox", "production"):
        collection = json.loads(example_source(f"postman/joju-{mode}.postman_collection.json"))
        env = json.loads(example_source(f"postman/joju-{mode}.postman_environment.json"))
        values = {row["key"]: row["value"] for row in env["values"]}
        assert values["base_url"] == "https://joju.invalid" and values["joju_mode"] == mode
        for item in collection["item"]:
            request = item["request"]
            assert item["protocolProfileBehavior"]["followRedirects"] is False
            if mode == "production":
                assert request["method"] == "GET" and not values["api_key"]
            else:
                assert request["url"].startswith("{{base_url}}/api/sandbox/")


def test_postman_collection_runs_in_newman(live_url, tmp_path):
    command = shutil.which("newman")
    if not command:
        pytest.skip("Newman not installed")
    for kind in ("collection", "environment"):
        data = example_source(f"postman/joju-sandbox.postman_{kind}.json")
        local = data.replace("https://joju.invalid", live_url)
        assert "joju.invalid" not in local
        (tmp_path / f"{kind}.json").write_text(local, encoding="utf-8")
    report = run_example([command, "run", "collection.json", "-e", "environment.json",
                          "--bail", "--ignore-redirects", "--color", "off"], tmp_path)
    assert "Paid" in report and "Session closed" in report
