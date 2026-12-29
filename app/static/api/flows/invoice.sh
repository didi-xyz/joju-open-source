#!/usr/bin/env bash
# Joju sandbox · Bash, curl 7.55+, Python 3
set -euo pipefail
base='https://joju.invalid/api/sandbox'
order='sandbox-order-1042'
field() { python3 -c 'import json,sys; print(json.load(sys.stdin)'"$1"')'; }
start=$(curl -qfsS --max-time 30 -H 'Content-Type: application/json' -d '{}' "$base/sessions")
token=$(field '["token"]' <<<"$start")

api() {
  printf 'Authorization: Bearer %s\n' "$token" |
    curl -qfsS --max-time 30 -H @- -H 'Content-Type: application/json' \
    -X "$1" "$base/workspace/v1$2" "${@:3}"
}
cleanup() {
  printf 'Authorization: Bearer %s\n' "$token" |
    curl -qfsS --max-time 30 -H @- -X DELETE "$base/sessions" >/dev/null
}
trap cleanup EXIT

customers=$(api GET '/customers?search=Alpine%20AG')
products=$(api GET '/products?search=Design')
create=$(python3 -c '
import json, sys
customer, = json.loads(sys.argv[1])
print(json.dumps(dict(client_id=sys.argv[2], customer_id=customer["id"])))
' "$customers" "$order")
draft=$(api POST /invoices -d "$create" -H "Idempotency-Key: $order-draft")
path="/invoices/$(field '["id"]' <<<"$draft")"
update=$(python3 -c '
import json, sys
product, = json.loads(sys.argv[1])
line = dict(product_id=product["id"], name=product["name"], quantity="2",
            price=product["price"], tax=product["tax"])
print(json.dumps(dict(version=json.loads(sys.argv[2])["version"], items=[line])))
' "$products" "$draft")
edited=$(api PUT "$path" -d "$update")
version=$(field '["version"]' <<<"$edited")
issued=$(api POST "$path/issue" -d "{\"version\":$version}" -H "Idempotency-Key: $order-issue")
field '["number"]' <<<"$issued"
api GET "$path/pdf" | python3 -c '
import sys
pdf=sys.stdin.buffer.read()
if not pdf.startswith(b"%PDF-"): sys.exit("Invalid PDF")
print(len(pdf), "PDF bytes")'

mail=$(api GET "$path/delivery")
options=$(python3 -c '
import json, sys
customer, = json.loads(sys.argv[1])
mail = json.loads(sys.argv[2])
print(json.dumps(dict(version=mail["version"], last_delivery_id=mail["last_delivery_id"],
                      recipient=customer["email"], sender=mail["sender"], link=False)))
' "$customers" "$mail")
preview=$(api POST "$path/delivery/preview" -d "$options")
python3 -c '
import json, sys
preview = json.loads(sys.argv[1])
if not preview["attachments"] or preview["recipient"] != json.loads(sys.argv[2])["recipient"]:
    sys.exit("Check preview")
' "$preview" "$options"
sent=$(api POST "$path/delivery" -d "$options" -H "Idempotency-Key: $order-mail")
[[ $(field '["status"]' <<<"$sent") == accepted ]] || { echo "Check delivery history"; exit 1; }

# Simulate a separate bank confirmation.
payment=$(api GET "$path" | python3 -c '
import json, sys
current = json.load(sys.stdin)
print(json.dumps(dict(version=current["version"], amount=current["totals"]["balance"],
                      currency=current["currency"], reference=sys.argv[1])))
' "$order")
paid=$(api POST "$path/payments" -d "$payment" -H "Idempotency-Key: $order-payment")
[[ $(field '["payment_state"]' <<<"$paid") == paid ]] || { echo "Check payment"; exit 1; }
echo "Sandbox: accepted, paid"
