"""Joju sandbox · Python 3.10+ · python -m pip install requests"""
import requests

base = "https://joju.invalid/api/sandbox"
workspace = base + "/workspace/v1"
order = "sandbox-order-1042"
start = requests.post(base + "/sessions", json={}, timeout=30, allow_redirects=False)
start.raise_for_status()
auth = {"Authorization": "Bearer " + start.json()["token"]}


def call(method, path, body=None, key=None):
    headers = auth.copy()
    if key:
        headers["Idempotency-Key"] = key
    response = requests.request(method, workspace + path, headers=headers, json=body,
                                timeout=30, allow_redirects=False)
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f"{method} {path}: HTTP {response.status_code}")
    return response.content if path.endswith("/pdf") else response.json()


try:
    customer, = call("GET", "/customers?search=Alpine%20AG")
    product, = call("GET", "/products?search=Design")
    draft = call("POST", "/invoices", {"client_id": order, "customer_id": customer["id"]}, order + "-draft")
    path = f'/invoices/{draft["id"]}'
    line = {"product_id": product["id"], "name": product["name"], "quantity": "2",
            "price": product["price"], "tax": product["tax"]}
    edited = call("PUT", path, {"version": draft["version"], "items": [line]})
    issued = call("POST", path + "/issue", {"version": edited["version"]}, order + "-issue")
    pdf = call("GET", path + "/pdf")
    if not pdf.startswith(b"%PDF-"):
        raise RuntimeError("Invalid PDF")
    print(issued["number"], len(pdf), "PDF bytes")

    mail = call("GET", path + "/delivery")
    options = {"version": mail["version"], "last_delivery_id": mail["last_delivery_id"],
               "recipient": customer["email"], "sender": mail["sender"], "link": False}
    preview = call("POST", path + "/delivery/preview", options)
    if not preview["attachments"] or preview["recipient"] != customer["email"]:
        raise RuntimeError("Check the email preview")
    sent = call("POST", path + "/delivery", options, order + "-mail")
    if sent["status"] != "accepted":
        raise RuntimeError("Check delivery history")

    # This payment simulates a separate bank confirmation.
    current = call("GET", path)
    paid = call("POST", path + "/payments", {
        "version": current["version"], "amount": current["totals"]["balance"],
        "currency": current["currency"], "reference": order,
    }, order + "-payment")
    if paid["payment_state"] != "paid":
        raise RuntimeError("Check the outstanding balance")
    print("Sandbox: accepted, paid")
finally:
    requests.delete(base + "/sessions", headers=auth, timeout=30, allow_redirects=False).raise_for_status()
