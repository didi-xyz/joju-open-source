"""Public reminder examples and private, browser-only mail drafts."""
from html import unescape
import re
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import expect
import pytest

from app import create_app
from app.public_reminder import REMINDER_EXAMPLE, REMINDER_TEMPLATES


@pytest.mark.parametrize("lang, heading", [
    ("de", "Mahnung schreiben"),
    ("fr", "Rédiger un rappel de paiement"),
    ("it", "Scrivi un sollecito di pagamento"),
    ("en", "Write a payment reminder"),
])
def test_public_letters_need_no_javascript_or_workspace(lang, heading):
    # Deliberately leave the database empty, with no application tables.
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False})
    response = app.test_client().get(f"/payment-reminder?lang={lang}")
    assert response.status_code == 200
    assert heading in response.text
    articles = re.findall(r"<article>(.*?)</article>", response.text, re.S)
    assert len(articles) == 3
    for article, template in zip(articles, REMINDER_TEMPLATES[lang], strict=True):
        # Ignore data attributes so only the actual server-rendered example counts.
        text = unescape(re.sub(r"<[^>]+>", "", article))
        assert template["subject"].format(**REMINDER_EXAMPLE) in text
        assert template["body"].format(**REMINDER_EXAMPLE) in text


def test_mobile_reminder_mail_draft_stays_in_browser(page, live_url):
    page.set_viewport_size({"width": 360, "height": 800})
    page.goto(f"{live_url}/payment-reminder?lang=de")
    mail = page.locator("#reminder-mail")
    amount = page.locator("#reminder-amount")
    preview = page.locator("#reminder-letters")
    expect(mail).to_be_visible()
    assert mail.get_attribute("href") is None
    requests = []
    page.on("request", lambda req: requests.append(unquote(req.url + (req.post_data or ""))))
    number = "RE-93 & A+B/#7"
    page.locator("#reminder-number").fill(number)
    assert mail.get_attribute("href") is None
    for sample in REMINDER_EXAMPLE.values():
        assert sample not in preview.inner_text()
    amount.fill("123,45")
    page.locator("#reminder-deadline").fill("2027-02-09")
    for stage, template in enumerate(REMINDER_TEMPLATES["de"]):
        page.locator(f'[name=reminder-stage][value="{stage}"] + span').click()
        if stage == 1:
            page.locator("#reminder-currency").select_option("EUR")
        currency = "EUR" if stage else "CHF"
        # Inspect the link without invoking a mail client or sending the message.
        draft = urlsplit(mail.get_attribute("href"))
        assert draft.scheme == "mailto" and not (draft.netloc or draft.path or draft.fragment)
        fields = parse_qs(draft.query, strict_parsing=True)
        assert fields.keys() == {"subject", "body"}
        assert fields["subject"] == [template["subject"].format(number=number)]
        body = template["body"].format(number=number, amount=f"{currency} 123.45", deadline="09.02.2027")
        assert [value.replace("\r\n", "\n") for value in fields["body"]] == [body]
        visible = preview.locator("article:visible")
        expect(visible.locator("h2")).to_have_text(fields["subject"][0])
        expect(visible.locator("p")).to_have_text(body)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    amount.fill("0")
    expect(page.locator("#reminder-error")).to_be_visible()
    expect(mail).to_have_attribute("aria-disabled", "true")
    assert mail.get_attribute("href") is None
    assert not any(token in req for req in requests for token in ("RE-93", "123,45", "123.45", "2027-02-09"))
