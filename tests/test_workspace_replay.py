"""Replay every Workspace operation against local services, including all exports."""

import re
import datetime
from io import BytesIO

from PIL import Image
from app.workspace_api import PREFIX
from app import receipt_reader
from app.webhook_dispatch import dispatch
from test_backend import app, register  # noqa: F401
from test_company_delivery import smtp, connect  # noqa: F401
from test_webhooks import inbox, URL as HOOK_URL  # noqa: F401
from test_workspace_api import permit
from test_contract_examples import validate_example


def png(color="yellow"):
    buf = BytesIO()
    Image.new("RGB", (550, 400), color).save(buf, "PNG")
    buf.seek(0)
    return buf, "receipt.png"


def test_workspace_replay(app, monkeypatch, smtp, inbox):
    monkeypatch.setattr(receipt_reader, "_ocr", lambda *a, **kw: "")
    today = datetime.date.today().isoformat()
    owner = register(app)
    auth, _ = permit(owner)
    auth.pop("Idempotency-Key")
    client = app.test_client()
    assert connect(owner).status_code == 303
    s = client.get("/api-docs/workspace.json").json
    unique = set()

    def verify(body, schema, label):
        validate_example(s, schema, body, label)

    def call(path, verb="get", body=None, file=None):
        url = path.split("?")[0]
        rule = next(
            route
            for route in s["paths"]
            if re.fullmatch(re.sub(r"{\w+}", "[0-9]+", route), url) and verb in s["paths"][route]
        )
        unique.add((rule, verb))
        op = s["paths"][rule][verb]
        if body is not None:
            verify(
                body, op["requestBody"]["content"]["application/json"]["schema"], verb + " " + path + " request"
            )
        args = {"data": {"file": file}} if file else {"json": body} if body is not None else {}
        r = client.open(PREFIX + path, method=verb.upper(), headers=auth, **args)
        assert r.status_code < 300, (verb, path, r.status_code, r.json)
        code = str(r.status_code)
        assert code in op["responses"], (verb, path, code)
        if code == "204":
            return
        assert r.mimetype in op["responses"][code]["content"], (path, r.mimetype)
        if r.is_json:
            schema = op["responses"][code]["content"][r.mimetype]["schema"]
            verify(r.json, schema, verb + " " + path)
            return r.json
        return r.data

    def post(path, body=None):
        return call(path, "post", body)

    def put(path, body):
        return call(path, "put", body)

    def delete(path, body=None):
        return call(path, "delete", body)

    for path in (
        "/profile",
        "/customers",
        "/products",
        "/tax-rates",
        "/invoices",
        "/expenses",
        "/expenses/schedules?currency=CHF",
        "/expenses/receipts",
        "/bank-imports",
        "/projects",
        "/projects/time",
        "/receipts",
        "/payroll?month=2027-04",
        "/schedules",
        "/payments",
        "/email/senders",
        "/email/deliveries",
    ):
        call(path)
    call("/logo", "post", file=png())
    call("/logos/1")
    put("/profile", dict(country="CH", language="en"))
    tax = post("/tax-rates", dict(name="VAT", rate="8.1"))
    put("/tax-rates", dict(default_ids=[tax["id"]]))
    delete("/tax-rates/" + str(tax["id"]))
    records = []
    for p in ("/products", "/customers"):
        row = post(p, dict(name="Test"))
        path = p + "/" + str(row["id"])
        put(path, dict(name="Test Co", **({"email": "buyer@example.test"} if p == "/customers" else {})))
        delete(path)
        post(path + "/restore")
        records.append(call(path))
    cust = records[-1]
    post("/preview", dict(customer={"name": "Example Co"}, items=[{"name": "Consulting", "price": "88"}]))
    for kind in ("invoice", "quote"):
        d = post("/invoices", dict(kind=kind, client_id="test-document-" + kind, customer_id=cust["id"]))
        url = "/invoices/" + str(d["id"])
        post(url + "/customers", dict(name="Other Co"))
        post(url + "/customers/search", dict(query="Other"))
        post(url + "/customers/search", dict(query="Test", id=cust["id"]))
        d = put(url, dict(version=d["version"], items=[dict(name="Consulting", price="80")]))
        d = call(url + "/attachments", "post", file=png())
        att = d["attachments"][0]
        call("/attachments/" + str(att["id"]))
        call(url + "/attachments/" + str(att["id"]), "patch", dict(append_to_pdf=False, version=d["version"]))
        d = delete(url + "/attachments/" + str(att["id"]))
        d = post(url + "/issue", dict(version=d["version"]))
        post(url + "/email-draft", dict(version=d["version"]))
        if kind == "invoice":
            get = call(url + "/delivery")
            payload = dict(version=get["version"], link=False)
            post(url + "/delivery/preview", payload)
            auth["Idempotency-Key"] = "invoice-email-test-1"
            post(url + "/delivery", payload)
            del auth["Idempotency-Key"]
            d = call(url)
            post(url + "/followup", dict(version=d["version"], days=4))
            post(url + "/followup", dict(version=d["version"], days=0))
        call("/invoices?kind=" + kind)
        call("/invoices?kind=" + kind + "&view=compact")
        call(url + "/pdf")
        post(url + "/share")
        delete(url + "/share")
        d = call(url)
        d = post(url + "/mark-sent", dict(version=d["version"]))
        if kind == "invoice":
            call("/customers/" + str(cust["id"]) + "/statement.pdf")
            post(
                "/schedules",
                dict(
                    version=0,
                    action="start",
                    source=d["id"],
                    first=(datetime.date.today() + datetime.timedelta(days=5)).isoformat(),
                    months=1,
                ),
            )
            d = post(url + "/payments", dict(amount="5.00"))
            p = call("/payments")[0]
            call("/payments/" + str(p["id"]) + "/receipt")
            d = post(
                url + "/payments/" + str(p["id"]) + "/correct", dict(version=d["version"], reason="Duplicate")
            )
            letters = call(url + "/reminders")
            letters = post(url + "/reminders", dict(version=letters["version"], level=1))
            post(
                url + "/reminders/" + str(letters["history"][0]["id"]) + "/email-draft",
                dict(version=letters["version"], email="owner@example.test"),
            )
            call(url + "/reminders/" + str(letters["history"][0]["id"]) + "/pdf")
            post(url + "/payments", dict(amount="8.00"))
            statement = call(url + "/credit-notes")
            change = dict(
                version=statement["version"], reason="Return", lines=[dict(position=1, amount="5.50")]
            )
            post(url + "/credit-notes/preview", change)
            note = post(url + "/credit-notes", change)
            call("/credit-notes/" + str(note["id"]) + "/pdf")
            final = post(url + "/credit-notes", dict(version=note["version"], reason="Return remainder"))
            post(
                url + "/refunds",
                dict(amount="4.00", method="Cash", reference="REF-003", version=final["version"]),
            )
            call(url + "/credit-notes")
            d = call(url)
        else:
            d = post(url + "/quote-decision", dict(version=d["version"], decision="accepted"))
            d2 = post(url + "/duplicate", dict(kind="invoice"))
        d = call(url)
        post(url + "/archive", dict(version=d["version"]))
        post(url + "/restore", dict(version=call(url)["version"]))
        unneeded = post(url + "/duplicate")
        delete("/invoices/" + str(unneeded["id"]), dict(version=unneeded["version"]))
    for path in (
        "/customers/export.xlsx",
        "/statistics/export.csv",
        "/statistics/business.xlsx",
        "/statistics/business.pdf",
        "/statistics/export.zip",
    ):
        call(path)
    from test_quote_workflow import issue_quote
    from test_quote_acceptance import signature, link, URL

    path, doc = issue_quote(owner)
    guest = app.test_client()
    assert guest.post(URL + "/sign", data=signature(guest, link(owner, path))).status_code == 200
    call("/invoices/" + str(doc["id"]) + "/signed-quote.pdf")
    call("/invoices/" + str(doc["id"]))
    from test_backend import issue

    for action in ("cancel", "revise"):
        path, doc = issue(owner)
        post(path[4:] + "/" + action, dict(reason="Duplicate"))
    proj = post("/projects", dict(name="Project A"))
    proj = call("/projects/1", "patch", dict(version=proj["version"], budget_minutes=600))
    entry = post("/projects/time", dict(project_id=1, day=today, seconds=1800))
    call("/projects/time/" + str(entry["id"]), "patch", dict(version=entry["version"], description="Example"))
    call("/projects/export.xlsx")
    entrant = call("/projects/time?project_id=1")
    timer = post("/projects/timer/start", dict(project_id=1))
    call("/projects/time")
    ended = post("/projects/timer/" + str(timer["id"]) + "/stop")
    delete("/projects/time/" + str(ended["id"]), dict(version=ended["version"]))
    post(
        "/projects/1/invoice",
        dict(
            rate="100.00",
            version=proj["version"],
            fingerprint=call("/projects/time?project_id=1")["fingerprint"],
        ),
    )
    receipt = call("/receipts", "post", file=png())["receipt"]
    call("/receipts", "post", file=png())
    call("/receipts")
    put("/receipts/1", dict(version=receipt["version"], day=today, currency="CHF", amount="23.00"))
    call("/receipts/1/original")
    post("/receipts/1/find-date")
    call("/receipts/1/preview")
    call("/receipts/export.xlsx")
    call("/receipts/export.zip")
    call("/receipts/export-count")
    delete("/receipts/1", dict(version=2))
    uploaded = call("/expenses/receipt-upload", "post", file=png("blue"))
    call("/expenses/receipts/" + str(uploaded["receipt"]["id"]) + "/original")
    call("/expenses/receipts")
    earnings = dict(start_date=today, label="Test", amount="25.00", currency="CHF")
    exp = post("/expenses", earnings)
    call("/expenses")
    exp = put("/expenses/1", dict(**earnings, day=today, version=exp["version"]))
    delete("/expenses/1", dict(day=today, version=exp["version"]))
    employee = post("/payroll/employees", dict(name="Alex", salary="5000.00"))
    emp = put(
        "/payroll/employees/1", dict(version=employee["version"], number="A1", email="employee@example.test")
    )
    call("/payroll")
    params = dict(employee_id=1, start="2027-04-01", end="2027-04-30")
    post("/payroll/calculate", params)
    post("/payroll/generate", params)
    call("/payroll/generated/1")
    call("/payroll/generated/1.pdf")
    inputs = dict(month="2027-04", entries=[dict(employee_id=1)])
    preview = post("/payroll/preview", inputs)
    post("/payroll/confirm", dict(**inputs, token=preview["token"]))
    call("/payroll/1.pdf")
    call("/payroll/export.zip?month=2027-04")
    call("/payroll?month=2027-04")
    for mailroute in ("/payroll/1/delivery", "/payroll/generated/1/delivery"):
        pre = call(mailroute)
        auth["Idempotency-Key"] = "payslip-email-" + str(len(mailroute))
        post(mailroute, dict(confirm=pre["recipient"], last_id=pre["last_id"]))
        del auth["Idempotency-Key"]
    post("/payroll/1/void", dict(reason="Duplicate"))
    hist = call("/payroll/employees/1/history")
    delete(
        "/payroll/employees/1/history",
        dict(slips=[{k: e[k] for k in ("id", "generated", "created_at")} for e in hist if e["can_delete"]]),
    ) if any(e["can_delete"] for e in hist) else None
    from test_reconciliation import profile, invoice, xml, entry

    assert profile(owner).status_code == 200
    doc = invoice(owner)
    raw = xml(entry(doc["payment_reference"]["value"]))
    preview_token = None
    for op in ("preview", "confirm"):
        path = "/bank-imports/" + op
        form = {"file": (BytesIO(raw), "statement.xml"), "choices": "{}"}
        if op == "confirm":
            assert preview_token
            form["token"] = preview_token
        r = client.post(PREFIX + path, headers=auth, data=form)
        assert r.status_code < 300, (r.status_code, r.json)
        response = s["paths"][path]["post"]["responses"][str(r.status_code)]["content"]["application/json"][
            "schema"
        ]
        verify(r.json, response, path)
        unique.add((path, "post"))
        if op == "preview":
            preview_token = r.json["token"]
        else:
            call("/bank-imports/" + str(r.json["id"]))

    for p in ("/customers", "/products"):
        post(p + "/upsert", dict(name="Repeat", external_id="store-4"))
        post(
            p + "/bulk",
            dict(items=[dict(name="Import", external_id="store-4"), dict(name="New", external_id="store-5")]),
        )
    smtp.dsn = True
    smtp.envelopes.clear()
    auth["Idempotency-Key"] = "checkout-180"
    sent = post(
        "/invoices/send",
        dict(customer=dict(name="Buyer", email="buyer@example.test"), items=[dict(name="Work", price="120")]),
    )
    del auth["Idempotency-Key"]
    token = re.search(r"ENVID=(joju-[0-9]+-[a-f0-9]{32})", smtp.envelopes[0])[1]
    report = (
        f"Original-Envelope-Id: {token}\r\nReporting-MTA: dns; mail.example.test\r\n\r\n"
        "Final-Recipient: rfc822; buyer@example.test\r\nAction: failed\r\nStatus: 5.1.1\r\n"
    )
    post(f"/email/deliveries/{sent['delivery']['id']}/bounces", dict(report=report))
    hook = post("/webhooks", dict(url=HOOK_URL, events=["customer.created"]))
    base = f"/webhooks/{hook['id']}"
    call("/webhooks")
    post(base + "/test", dict(version=hook["version"]))
    with app.app_context():
        assert dispatch() == 1
    version = call(base)["version"]
    post("/customers", dict(name="Notify"))
    with app.app_context():
        assert dispatch() == 1
    history = call(base + "/deliveries")
    delivery_id = history["items"][-1]["id"]
    queued = post(base + f"/deliveries/{delivery_id}/replay", dict(version=version))
    edited = call(base, "patch", dict(version=queued["version"], events=["email.failed"]))
    rotated = post(base + "/rotate", dict(version=edited["version"]))
    delete(base, dict(version=rotated["version"]))
    assert unique == {(path, method) for path, methods in s["paths"].items() for method in methods}
