# Joju invoice API

Open `/api-docs/invoices.md` on the installation that issued your key. In the source checkout, the URLs and Host headers are examples for the hosted service. Check the destination before using real credentials.

[OpenAPI 3.1](https://joju.ch/openapi.json) · [Full API guide](https://joju.ch/api-docs?lang=en)

Use `https://joju.ch` for all three requests. Creating a draft saves a real invoice and allocates its number. No email is sent.

## 1. Connect one company

An owner or administrator selects the company and creates an **Invoices** key in [Settings → API keys](https://joju.ch/settings/api). Leave issuing and archiving off for this workflow. The key can read only invoices it created, including subsequent edits in Joju.

Store the key in a server-side secret manager. Substitute the secret for `$JOJU_API_KEY` in the headers at request time. Keep it out of prompts, logs, browser code and URLs.

## 2. Create a draft

Use a unique `Idempotency-Key` per intended invoice. Save it and the request body before sending. The key accepts 1–128 ASCII letters, digits or `_.:-`. Send decimal values as strings with a period.

```http
POST /api/v1/invoices HTTP/1.1
Host: joju.ch
Authorization: Bearer $JOJU_API_KEY
Content-Type: application/json
Idempotency-Key: order-2048

{
  "customer": {"name": "Example Studio", "country": "CH"},
  "currency": "CHF",
  "terms": 30,
  "reference": "Order 2048",
  "issue": false,
  "items": [
    {"name": "Design", "quantity": "2", "unit": "h", "price": "120.00", "tax": "8.1"}
  ]
}
```

On `201 Created`, save the JSON field `id`. This example returns `state` of `draft` and `totals.total` of `"259.44"`. Review and issue the draft in Joju. Setting `issue` to `true` when creating a new invoice finalizes it immediately and requires issuing permission.

## 3. Read the invoice and download its PDF

Replace `{id}` with the numeric ID from the response. The first request returns current JSON, including `state`, `totals.balance` and the relative `pdf_url`.

```http
GET /api/v1/invoices/{id} HTTP/1.1
Host: joju.ch
Authorization: Bearer $JOJU_API_KEY
```

The second request works for drafts too. Check for `200 OK` and `application/pdf` before saving the response bytes. The PDF may include bank details and attachments.

```http
GET /api/v1/invoices/{id}/pdf HTTP/1.1
Host: joju.ch
Authorization: Bearer $JOJU_API_KEY
```

## Recovery

- After a timeout, temporary server error or `429`, back off. Retry creation with the **same API key, Idempotency-Key and unchanged JSON values**. A replay returns `200` and the current invoice. Switching credentials or generating another key can create a duplicate.
- On `409`, check the original request and saved invoice before continuing. A changed body conflicts with an existing idempotency key.
- On `401` or `403`, check credentials and permissions. On `404`, check the ID and original API key. On `422`, review the error and company payment settings.

## Email an issued document

Issuing an invoice leaves email delivery up to you. Direct sending requires a separate **Custom access** key with email permissions on a trusted server and a connected company mailbox. [Preview an email, choose a recipient and check delivery history](https://joju.ch/api-docs/delivery.md). Keep the original invoice key for the scoped requests above.
