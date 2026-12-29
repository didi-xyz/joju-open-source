"""Use the real CSRF-protected import and payment routes in a disposable company."""

from playwright.sync_api import expect

from app.i18n import business_today
from test_management import workspace  # noqa: F401


def qr_invoice(page):
    return page.evaluate("""async () => {
        const url = '/api/invoices/8'
        const draft = await api(url)
        const doc = await api(url, 'PUT', {
            version: draft.version, branding: {...draft.branding, swiss_qr: true},
            items: [{name: 'Sample work', quantity: '1', price: '100.00', tax: '0'}],
        })
        return api(url + '/issue', 'POST', {version: doc.version})
    }""")


def statement(reference, *, reverse=False):
    other = "" if reverse else """
        <Ntry><Amt Ccy="CHF">45.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><Sts><Cd>BOOK</Cd></Sts>
        <BookgDt><Dt>{date}</Dt></BookgDt><AcctSvcrRef>manual-bank-id</AcctSvcrRef>
        <NtryDtls><TxDtls><RmtInf><Ustrd>&lt;em&gt;Example&lt;/em&gt;</Ustrd></RmtInf>
        </TxDtls></NtryDtls></Ntry>"""
    day = business_today().isoformat()
    xml = f"""<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08">
        <BkToCstmrStmt><Stmt><Acct><Id><IBAN>CH9300762011623852957</IBAN></Id><Ccy>CHF</Ccy></Acct>
        <Ntry><Amt Ccy="CHF">120.00</Amt><CdtDbtInd>{'DBIT' if reverse else 'CRDT'}</CdtDbtInd>
        <RvslInd>{str(reverse).lower()}</RvslInd><Sts><Cd>BOOK</Cd></Sts>
        <BookgDt><Dt>{day}</Dt></BookgDt><AcctSvcrRef>credit-bank-id</AcctSvcrRef>
        <NtryDtls><TxDtls><RmtInf><Strd><CdtrRefInf><Tp><CdOrPrtry><Cd>SCOR</Cd></CdOrPrtry></Tp>
        <Ref>{reference}</Ref></CdtrRefInf></Strd></RmtInf></TxDtls></NtryDtls></Ntry>
        {other.format(date=day)}</Stmt></BkToCstmrStmt></Document>"""
    return {"name": "sample.xml", "mimeType": "application/xml", "buffer": xml.encode()}


def test_statement_review_on_phone_and_reversal_on_desktop(workspace, live_url):
    page = workspace
    page.emulate_media(color_scheme="dark")
    page.set_viewport_size({"width": 320, "height": 740})
    page.goto(live_url + "/payments")
    ref = qr_invoice(page)["payment_reference"]["value"]
    upload = page.locator("#bank-file")
    upload.set_input_files(statement(ref))
    credit, manual = [page.locator(f'.bank-row[data-index="{i}"]') for i in (0, 1)]
    expect(credit).to_contain_text("Overpaid")
    expect(credit).to_contain_text("CHF 20.00")
    expect(credit.locator(".bank-select")).not_to_be_checked()
    expect(manual).to_contain_text("Unmatched")
    expect(manual).to_contain_text("<em>Example</em>")
    expect(manual.locator("em")).to_have_count(0)
    expect(page.locator(".bank-confirm")).to_be_disabled()
    credit.locator(".bank-select").click()
    expect(credit.locator(".bank-select")).to_be_checked()
    manual.locator(".bank-match").click()
    picker = page.locator(".bank-picker")
    picker.locator("input").fill("1047")
    picker.locator(".bank-option").click()
    expect(manual).to_contain_text("Partially paid")
    expect(manual).to_contain_text("INV-1047")
    manual.locator(".bank-select").click()
    expect(manual).to_contain_text("Skipped")
    manual.locator(".bank-select").click()
    expect(manual.locator(".bank-select")).to_be_checked()
    expect(page.locator(".bank-footer")).to_contain_text("CHF 145.00")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("async () => (await api('/api/invoices/8')).totals.paid") == "0.00"
    page.locator(".bank-confirm").click()
    expect(page.locator(".bank-footer")).to_contain_text("Recorded · 2 / 2")
    expect(page.locator(".mg-table")).to_contain_text("INV-1048")
    assert page.evaluate("async () => (await api('/api/invoices/8')).totals.paid") == "100.00"
    page.locator(".bank-history").click()
    page.locator(".bank-history-row").click()
    expect(manual).to_contain_text("INV-1047")
    expect(manual).not_to_contain_text("Example")
    page.locator(".bank-close").click()
    upload.set_input_files(statement(ref))
    expect(credit).to_contain_text("Duplicate")
    expect(manual).to_contain_text("Duplicate")
    expect(page.locator(".bank-confirm")).to_be_disabled()
    page.locator(".bank-close").click()
    page.set_viewport_size({"width": 1366, "height": 850})
    upload.set_input_files(statement(ref, reverse=True))
    expect(credit).to_contain_text("Reversal")
    expect(page.locator(".bank-footer")).to_contain_text("CHF -100.00")
    page.locator(".bank-confirm").click()
    expect(page.locator(".bank-footer")).to_contain_text("Recorded · 1 / 1")
    rows = page.locator(".mg-table tr").filter(has_text="INV-1048")
    expect(rows).to_have_count(2)
    expect(rows.locator('a[href^="/payments/"]')).to_have_count(0)
    page.goto(live_url + "/invoices/8")
    expect(page.locator(".mg-balance")).to_contain_text("100.00")
    expect(page.locator(".mg-timeline")).to_contain_text("Payment reversed")
    expect(page.get_by_role("link", name="Payment receipt")).to_have_count(0)
    expect(page.get_by_role("button", name="Record payment")).to_be_visible()


def test_account_error_and_stale_review_do_not_record_payments(workspace, live_url):
    page = workspace
    page.goto(live_url + "/payments")
    ref = qr_invoice(page)["payment_reference"]["value"]
    sample = statement(ref)
    sample["buffer"] = sample["buffer"].replace(b"120.00", b"100.00")
    upload = page.locator("#bank-file")
    upload.set_input_files({
        **sample, "buffer": sample["buffer"].replace(b"CH9300762011623852957", b"CH5800791123000889012"),
    })
    alert = page.locator(".mg-notice[role=alert]").first
    expect(alert).to_contain_text("IBAN")
    expect(page.locator(".bank-row")).to_have_count(0)
    upload.set_input_files(sample)
    first = page.locator(".bank-row").first
    expect(first).to_contain_text("Matched")
    expect(first.locator(".bank-select")).to_be_checked()
    # Another operator records a payment before this preview is confirmed.
    page.evaluate("() => api('/api/invoices/8/payments', 'POST', {amount: '10.00'})")
    page.locator(".bank-confirm").click()
    expect(alert).to_contain_text("preview")
    expect(page.locator(".bank-confirm")).to_be_hidden()
    page.get_by_role("button", name="Refresh preview").click()
    expect(first).to_contain_text("Overpaid")
    expect(first.locator(".bank-select")).not_to_be_checked()
    expect(page.locator(".bank-confirm")).to_be_disabled()
    assert page.evaluate("async () => (await api('/api/invoices/8')).totals.paid") == "10.00"
    assert page.evaluate("() => api('/api/bank-imports')") == []


def test_owner_links_statement_account_and_issues_separate_bank_key(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 360, "height": 760})
    page.goto(live_url + "/settings#billing")
    page.get_by_label("IBAN", exact=True).fill("CH44 3199 9123 0008 8901 2")
    page.get_by_label("Statement IBAN", exact=True).fill("CH93 0076 2011 6238 5295 7")
    with page.expect_response(lambda r: r.request.method == "PUT" and "/api/profile" in r.url) as saved:
        page.get_by_role("button", name="Save settings").click()
    assert saved.value.json()["statement_iban"] == "CH9300762011623852957"
    page.reload()
    expect(page.get_by_label("Statement IBAN", exact=True)).to_have_value("CH9300762011623852957")
    page.goto(live_url + "/settings/api")
    page.locator(".topbar").get_by_role("button", name="Create key").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Key name").fill("Bank sync")
    dialog.get_by_label("Bank reconciliation only").check()
    expect(dialog.get_by_label("Allow this key to issue invoices")).to_be_disabled()
    dialog.get_by_role("button", name="Create key").click()
    dialog.get_by_role("button", name="Done").click()
    page.reload()
    expect(page.locator(".keys-row")).to_contain_text("Bank reconciliation")
    assert page.evaluate("() => api('/api/settings/keys').then(items => items[0].can_reconcile)")
