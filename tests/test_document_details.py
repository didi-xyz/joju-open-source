"""Action placement and link history on a small screen, without sending mail."""

from playwright.sync_api import expect
from test_management import workspace  # noqa: F401


def test_mobile_summary_and_private_link_history(workspace, live_url):  # noqa: F811
    page = workspace
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(live_url + "/invoices/2")
    expect(page.locator(".mg-balance")).to_be_in_viewport()
    expect(page.get_by_role("button", name="Record payment")).to_be_in_viewport()
    expect(page.get_by_role("link", name="Connect your mailbox")).to_be_in_viewport()
    repeat = page.get_by_role("link", name="Recurring invoice")
    expect(repeat).to_be_visible()
    assert repeat.get_attribute("href") == "/automations?source=2&workspace=1#schedule"
    assert page.locator(".mg-automation-tools").bounding_box()["y"] < page.locator(".mg-paper").bounding_box()["y"]
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.get_by_role("button", name="Share link").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Create link").click()
    link = dialog.get_by_role("textbox").input_value()
    assert link.startswith(live_url + "/shared/")
    assert page.request.get(link).status == 200
    page.reload()
    views = page.locator(".mg-link-views")
    expect(views.locator("summary")).to_contain_text("Link views (1)")
    views.locator("summary").click()
    expect(views.locator("time")).to_be_visible()
    expect(views).to_contain_text("Email security tools")
    expect(page.get_by_role("button", name="Revoke link")).to_be_visible()
    page.set_viewport_size({"width": 1280, "height": 800})
    assert page.locator(".mg-document-summary").bounding_box()["x"] > page.locator(".mg-paper").bounding_box()["x"]
    expect(page.get_by_role("button", name="Duplicate")).to_be_visible()
    expect(page.get_by_role("link", name="Print")).to_be_visible()
