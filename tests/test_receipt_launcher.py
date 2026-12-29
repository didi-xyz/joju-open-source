"""The source launcher needs an explicit destination. Downloads keep a fixed one."""
import subprocess
import sys
from pathlib import Path

import pytest

from tools.receipt_inbox import configured_host


@pytest.mark.parametrize("origin", [
    "", "https://joju.invalid", "http://billing.example", "https://user@billing.example",
    "https://billing.example:0", "https://billing.example:88888", "https://billing.example/path",
    "https://billing.example?query", "https://billing.example#section", "https://billing..example",
])
def test_bad_destination_before_credentials(origin):
    with pytest.raises(SystemExit, match="PUBLIC_URL"):
        configured_host(origin)


def test_checkout_requires_explicit_destination(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    wrapper = root / "tools/receipt_inbox.py"
    template = root / "app/static/api/receipt_inbox.py"
    monkeypatch.setenv("PUBLIC_URL", "https://billing.example:8443")
    for path, host in ((wrapper, "billing.example:8443"), (template, "joju.invalid")):
        result = subprocess.run([sys.executable, str(path), "--help"], capture_output=True,
                                text=True, check=True, timeout=10)
        assert host in result.stdout
        other = "joju.invalid" if path == wrapper else "billing.example:8443"
        assert other not in result.stdout
    result = subprocess.run([sys.executable, str(template), "--run"], capture_output=True,
                            text=True, check=False, timeout=10)
    assert result.returncode == 2 and "configured importer" in result.stderr
