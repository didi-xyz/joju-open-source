(
  set +x
  set -e
  url='https://joju.invalid/api/v1/invoices'
  read -rsp 'Joju API key: ' joju_key
  printf '\n'
  joju_request() {
    printf 'Authorization: Bearer %s\n' "$joju_key" |
      curl --disable --silent --show-error --fail --header @- "$@"
  }

  draft=$(joju_request "$url" \
    -H 'Content-Type: application/json' \
    -H 'Idempotency-Key: joju-example-1052' \
    --data '{
  "customer": {
    "name": "Alpine AG",
    "address": "Marktgasse 5",
    "postal_code": "3011",
    "city": "Bern",
    "country": "CH"
  },
  "reference": "Order 1052",
  "terms": 30,
  "currency": "CHF",
  "items": [
    {"name": "Design", "quantity": "2", "unit": "hr",
     "price": "120.00", "tax": "8.1"}
  ]
}')

  id=$(python3 -c 'import json,sys; print(int(json.load(sys.stdin)["id"]))' <<< "$draft")
  joju_request "$url/$id"
  joju_request "$url/$id/pdf" --output "invoice-$id.pdf"
)
