from getpass import getpass
import json
import requests

doc = int(input("Invoice ID: "))
url = f"https://joju.invalid/api/workspace/v1/invoices/{doc}/delivery"
headers = {"Authorization": "Bearer " + getpass("Joju workspace key: ")}


def call(method, path, **kwargs):
    response = requests.request(method, path, headers=headers, timeout=60,
                                allow_redirects=False, **kwargs)
    if not 200 <= response.status_code < 300:
        raise SystemExit(f"HTTP {response.status_code}. Check delivery history.")
    return response.json()


draft = call("GET", url)
print("Connected:", ", ".join(draft["senders"]))
data = {k: draft[k] for k in ("version", "last_delivery_id", "subject", "body")}
for field in ("sender", "recipient"):
    data[field] = input(f"{field} [{draft[field]}]: ").strip() or draft[field]
data["link"] = False
preview = call("POST", url + "/preview", json=data)
print(json.dumps(preview, indent=2, ensure_ascii=False))

if data["last_delivery_id"]:
    print("Previous delivery found. Review history before resending.")
elif input("Type SEND to email this PDF, or press Enter to stop: ") == "SEND":
    headers["Idempotency-Key"] = f"invoice-{doc}-first-email"
    print(call("POST", url, json=data))
