"""Named taxes in both editors and catalog forms, with real CSRF and autosave."""
from playwright.sync_api import expect

from test_editor import button, login, no_overflow, saved


def setup_rates(page, url):
    login(page, url)
    return page.evaluate("""async () => {
        const add = (name, rate) => api('/api/tax-rates', 'POST', {name, rate});
        const a = await add('City levy', '2.125');
        const b = await add('Local tax', '2.125');
        await add('City levy', '3.75');
        await add('High rate', '99');
        await api('/api/tax-rates', 'PUT', {default_ids:[a.id, b.id]});
        return a.id;
    }""")


def test_named_taxes_inline_product_and_saved_snapshot(page, live_url):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_viewport_size({"width": 375, "height": 790})
    first_rate = setup_rates(page, live_url)
    page.goto(live_url + "/invoices/new")
    button(page, "Add item").click()
    page.get_by_label("Item name 1").fill("Hotel stay")
    page.get_by_label("Unit price 1").fill("100")
    button(page, "Item options 1").click()
    line = page.locator(".line-entry").first
    rate = line.get_by_label("Tax %", exact=True)
    expect(rate).to_have_value("4.25")
    expect(line.get_by_label("High rate 99%")).to_be_disabled()
    expect(line.get_by_label("City levy 2.125%")).to_be_checked()
    line.get_by_label("Local tax 2.125%").uncheck()
    line.get_by_label("City levy 3.75%").check()
    expect(rate).to_have_value("5.875")
    expect(page.locator(".sum-total")).to_contain_text("105.88")
    no_overflow(page)
    button(page, "Save to catalog").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("Use company rates")).not_to_be_checked()
    dialog.get_by_label("Local tax 2.125%").check()
    expect(dialog.get_by_label("Tax %", exact=True)).to_have_value("8")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    button(dialog, "Save and use").click()
    expect(rate).to_have_value("8")
    saved(page)
    product, = page.request.get(live_url + "/api/products?q=Hotel").json()
    assert not product["inherit_tax"] and len(product["taxes"]) == 3
    page.evaluate("id => api('/api/tax-rates/' + id, 'DELETE')", first_rate)
    page.reload()
    button(page, "Item options 1").click()
    expect(line.get_by_label("City levy 2.125%")).to_be_checked()
    button(page, "Duplicate item").click()
    button(page, "Item options 2").click()
    page.locator(".line-entry").last.get_by_label("Tax %", exact=True).fill("1.5")
    expect(rate).to_have_value("8")
    saved(page)
    items = page.request.get(page.url.replace("/invoices/", "/api/invoices/").removesuffix("/edit")).json()["items"]
    assert len(items[0]["taxes"]) == 3
    assert items[1]["tax"] == "1.5" and items[1]["taxes"] == []
    assert not errors


def test_catalog_inheritance_and_quote_opt_out(page, live_url):
    setup_rates(page, live_url)
    page.goto(live_url + "/products")
    button(page, "New item").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Product or service name").fill("Taxed service")
    dialog.get_by_label("Unit price").fill("100")
    expect(dialog.get_by_label("Tax (%)")).to_have_value("4.25")
    button(dialog, "Save item").click()
    button(page, "Taxed service").click()
    expect(dialog.get_by_label("Use company rates")).to_be_checked()
    dialog.get_by_label("City levy 3.75%").check()
    expect(dialog.get_by_label("Tax (%)")).to_have_value("8")
    expect(dialog.get_by_label("Use company rates")).not_to_be_checked()
    button(dialog, "Save item").click()
    expect(page.locator(".mg-catalog")).to_contain_text("City levy 3.75%")
    page.goto(live_url + "/quotes/new")
    button(page, "Add item").click()
    page.get_by_label("Item name 1").fill("Taxed service")
    page.get_by_role("option", name="Taxed service").click()
    button(page, "Item options 1").click()
    line = page.locator(".line-entry")
    expect(line.get_by_label("Tax %", exact=True)).to_have_value("8")
    button(line, "Clear all").click()
    expect(line.get_by_label("Tax %", exact=True)).to_have_value("0")
    expect(page.locator(".sum-total")).to_contain_text("100.00")
    saved(page)
    page.reload()
    button(page, "Item options 1").click()
    expect(line.locator(".item-taxes input:checked")).to_have_count(0)
    expect(line.get_by_label("Tax %", exact=True)).to_have_value("0")
    product, = page.request.get(live_url + "/api/products?q=Taxed").json()
    assert product["tax"] == "8" and len(product["taxes"]) == 3
