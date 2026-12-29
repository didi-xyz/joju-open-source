"""Public time entry, print and handoff to an isolated guest invoice."""
import re
from io import BytesIO

import pytest
from playwright.sync_api import expect
from pypdf import PdfReader
from werkzeug.datastructures import MultiDict

from app import create_app
from app.presence import public_views
from app.work_report import work_prefill


def times(**changes):
    return MultiDict({"rate": "100", "day": "2026-01-02", "start": "08:00", "end": "12:00",
                      "pause": "15", "activity": "Workshop", **changes})


def test_report_minutes_and_rounding():
    line = work_prefill(times(), "de")["item"]
    assert (line["quantity"], line["price"], line["unit"]) == ("3.75", "100", "h")
    assert "02.01.2026 · 3 h 45 min · Workshop" in line["description"]
    # 2 x 1 min at 100/hour rounds once to 3.33 instead of 3.34.
    pair = times(end="08:01", pause="0")
    pair.update(times(start="13:00", end="13:01", pause="0"))
    line = work_prefill(pair, "it")["item"]
    assert line["price"] == "3.33" and line["quantity"] == "1"
    assert "0 h 02 min × CHF 100.00/h" in line["description"]
    assert work_prefill(times(rate="99,90", end="08:01", pause=""), "fr")["item"]["price"] == "1.67"
    pair.update(times(start="08:00", end="08:30", pause="0"))
    with pytest.raises(ValueError, match="overlap"):
        work_prefill(pair, "fr")


@pytest.mark.parametrize("change", [
    {"day": "2026-02-30"}, {"end": "08:00"}, {"end": "24:00"}, {"pause": "240"}, {"pause": "-1"},
    {"rate": "0"}, {"rate": "NaN"}, {"rate": "1.111"}, {"rate": "0.01", "end": "08:01", "pause": "0"},
    {"activity": ["one", "two"]}, {"project": "X"*101}, {"start": "9:00"},
])
def test_report_rejects_invalid_input(change):
    with pytest.raises(ValueError):
        work_prefill(times(**change), "en")


def test_public_post_is_protected_and_bounded():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "RATELIMIT_ENABLED": False})
    client = app.test_client()
    assert client.post("/free", data=times()).status_code == 400
    client.get("/work-report", follow_redirects=True)
    with client.session_transaction() as session:
        assert "csrf_token" in session
    token = re.search('name="csrf_token" value="([^"]+)"', client.get("/work-report", follow_redirects=True).text)[1]
    response = client.post("/free?lang=it", data=times(csrf_token=token, customer="</script><img src=x>"))
    assert response.status_code == 200 and "noindex" in response.headers["X-Robots-Tag"]
    assert "no-store" in response.headers["Cache-Control"] and "</script><img src=x>" not in response.text
    assert "work-prefill" not in client.get("/free", follow_redirects=True).text
    with app.app_context():
        actions = public_views()["actions"]
        assert actions["report"]["today"] == 1
        assert actions["pdf"]["today"] == 0
    data = times()
    for _ in range(31):
        data.update(times())
    with pytest.raises(ValueError):
        work_prefill(data, "en")


def test_report_in_browser(page, live_url):
    page.set_default_timeout(7000)
    page.set_viewport_size({"width": 360, "height": 780})
    calls = []
    page.on("request", lambda req: calls.append(req.url))
    page.goto(live_url + "/work-report?lang=en")
    def get(name):
        return page.locator(f"#wr-form input[name={name}]")
    get("business").fill("Clear Works")
    get("customer").fill("Lake Stand")
    get("project").fill("Support")
    page.locator("#wr-example").click()
    expect(page.locator("#wr-net")).to_have_text("CHF 375.00")
    get("activity").fill("Meeting <script>")
    page.locator("#wr-add").click()
    get("start").last.fill("13:00")
    get("end").last.fill("12:00")
    expect(page.locator("#wr-error")).to_be_visible()
    expect(page.locator("#wr-net")).to_have_text("–")
    get("start").last.fill("11:59")
    expect(page.locator("#wr-overlap")).to_be_visible()
    get("start").last.fill("13:00")
    get("end").last.fill("13:01")
    expect(page.locator("#wr-hours")).to_have_text("3 h 46 min")
    expect(page.locator("#wr-net")).to_have_text("CHF 376.67")
    assert not any("/free" in url or "Lake" in url for url in calls)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pdf = PdfReader(BytesIO(page.pdf(prefer_css_page_size=True)))
    assert len(pdf.pages) == 1 and abs(float(pdf.pages[0].mediabox.width) - 595) < 2
    text = pdf.pages[0].extract_text()
    assert "Lake Stand" in text and "376.67" in text and "Meeting <script>" in text
    assert "Print blank form" not in text and "Create account" not in text
    page.evaluate("() => { window.print = () => window.dispatchEvent(new Event('beforeprint')) }")
    page.locator("#wr-blank").click()
    assert "Lake Stand" not in page.locator("#wr-paper").text_content()
    assert page.locator("#wr-paper tbody tr").count() == 10
    expect(get("customer")).to_have_value("Lake Stand")
    with page.context.expect_page() as opened:
        page.locator("#wr-invoice").click()
    invoice = opened.value
    invoice.set_default_timeout(8500)
    expect(invoice).to_have_url(live_url + "/free?lang=en")
    expect(invoice.locator(".sum-total")).to_contain_text("CHF 376.67")
    expect(invoice.get_by_label("Your business", exact=True)).to_have_value("Clear Works")
    expect(invoice.get_by_label("Customer name", exact=True)).to_have_value("Lake Stand")
    expect(invoice.get_by_label("Item name 1")).to_have_value("Support")
    assert invoice.evaluate("window.opener === null")
    assert not invoice.evaluate("JSON.stringify(localStorage).includes('Lake Stand')")
    with invoice.expect_download() as download:
        invoice.locator(".download").click()
    assert "376.67" in PdfReader(download.value.path()).pages[0].extract_text()
    invoice.on("dialog", lambda dialog: dialog.accept())
    invoice.locator(".reset").click()
    expect(invoice.get_by_label("Your business", exact=True)).to_have_value("")
    expect(invoice.get_by_label("Item name 1")).to_have_value("")
    invoice.close()
    page.locator(".wr-remove").last.click()
    expect(page.locator("#wr-net")).to_have_text("CHF 375.00")
    assert "Lake Stand" not in page.request.get(live_url + "/free?lang=en").text()
