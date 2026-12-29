"""Run the anonymous deployment checks against Joju on loopback."""
import pytest

from tools.check_launch import verify


@pytest.fixture
def own_domain(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://billing.example.org")


def test_check_custom_installation(own_domain, live_url):
    verify(live_url, "https://billing.example.org")
    verify(live_url)
    with pytest.raises(RuntimeError, match="canonical"):
        verify(live_url, "https://wrong.example.org")


@pytest.mark.parametrize("origin", [
    "http://billing.example.org",
    "https://name:pass@billing.example.org",
    "https://billing.example.org/path",
    "https://billing.example.org?key=secret",
    "https://billing.example.org:65536",
    "http://127.0.0.1:0",
])
def test_reject_unsafe_origin_before_requests(origin):
    with pytest.raises(ValueError):
        verify(origin)


def test_hosted_service_must_advertise_https():
    with pytest.raises(ValueError, match="HTTPS"):
        verify("https://service.onrender.com", "http://127.0.0.1:8000")
