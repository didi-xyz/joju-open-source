"""Exercise the production verification path with a fake delivery transport."""
from unittest.mock import patch

from app.agreements import edition


def verified_post(client, path, **kwargs):
    if path.split("?")[0] == "/register":
        kwargs["data"] = {**kwargs["data"], "accept_terms": edition()}
    elif path == "/invite/accept":
        kwargs["json"] = {**kwargs["json"], "accept_terms": edition(False)}
    with patch("app.verification.send_code", return_value=True) as sent:
        response = client.post(path, **kwargs)
    if not sent.called:
        return response
    url = response.json["url"] if response.is_json else response.location
    assert url.startswith("/verify-email")
    return client.post(url, data={"code": sent.call_args.args[1]})


def confirm_in_browser(page):
    page.locator('input[name="code"]').fill("12345678")
    page.locator(".verify-code .primary").click()
