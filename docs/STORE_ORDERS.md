# Review paid shop orders in Joju

**Check the destination before connecting a shop.** In a source checkout the links use the hosted service. For a private installation, open `/api-docs/connectors/orders.md` on your own server. [Download store_orders.py](https://joju.ch/static/api/store_orders.py) from the installation that issued your key and check the hostname used for the preview and proposal requests.

Run the downloaded importer on a trusted computer with Python 3.11 or later. It polls your shop and can submit invoice proposals for an owner to review in Joju. It never changes a store order, issues invoices, books payments or sends email.

## Credentials

Use a scheduled task’s private environment or a secret manager. Keep one task and one connection per shop and company.

| Store | Configuration |
| --- | --- |
| WooCommerce | Set `WOO_HOST` to the canonical shop hostname, e.g. `shop.example.com`, without protocol or path. Create [read-only WooCommerce REST credentials](https://developer.woocommerce.com/docs/apis/rest-api/authentication/) and set `WOO_CONSUMER_KEY` and `WOO_CONSUMER_SECRET`. Requires HTTPS [v3 orders](https://developer.woocommerce.com/docs/apis/rest-api/v3/orders/) at the site root. |
| Shopify | Set `SHOPIFY_HOST` to your permanent `your-store.myshopify.com` domain and `SHOPIFY_ACCESS_TOKEN` to a current Admin API token. Request `read_orders` and access to the [billing name and address](https://shopify.dev/docs/api/admin-graphql/latest/objects/Order). The task must supply renewed credentials when necessary. By default Shopify exposes the last 60 days of orders. The importer reads [orders over GraphQL](https://shopify.dev/docs/api/admin-graphql/latest/queries/orders) using API version 2026-10. |
| Joju | For preview or submission, open the correct company and create an assistant key with only `invoice_drafts`. Set `JOJU_API_KEY` and keep its value out of shell history. Rotate that key in place so retries continue to refer to the same orders. |

## First run

1. Check eligibility locally with `python store_orders.py --store woo --days 2`. For Shopify replace `woo` with `shopify`. No customer information reaches Joju in this mode.
2. Add `--preview` to send eligible order details to joju.ch for validation without saving a request. The billing name and address, items, tax, currency and order reference are included. Each order must match Joju’s calculated currency, tax and total.
3. Add `--submit` instead to queue matching proposals for owner review. Check **Automations** in Joju. Approving creates a numbered draft. Orders already paid are marked **PAID** in the reference. Verify the source order, check for refunds and avoid billing the customer twice. After issuing, record or reconcile the existing payment in Joju before sharing. A paid reference alone never settles a balance.
4. To run daily, schedule the command with an overlapping window such as `--days 2` and monitor its output. For a fixed range start use `--since 2026-11-01`. Both apply to order updates from midnight UTC. The importer reads up to 500 WooCommerce orders or 100 paid Shopify orders per run. A page limit warning requires manual review.

Orders are identified by store host, platform and immutable order ID within a Joju connection. Repeated submissions with the same values reuse the request. Changing hostname, company or key identity may duplicate a proposal. After any store-side edit, cancellation or refund, check the corresponding pending proposal or issued invoice manually. This import never adjusts existing records. Review requests within 14 days.

The importer handles simple paid orders in CHF, EUR, USD and GBP with a complete billing address. One explicit tax rate per line is supported. WooCommerce needs its stored `rate_percent` for taxed items. Shopify supports tax-inclusive pricing. Complex orders, discounts, missing fields, refunds, unsupported fees or rates, rounding differences, more than 40 Shopify products or 5 shipping options require review. WooCommerce requires a paid date and processing or completed status.

Exit 0 means the batch completed. Exit 1 means the sync stopped. Correct the connection or query and retry with the same key. Exit 2 flags manual review or invalid command options. Inspect source order IDs in your shop. Never bypass mismatched tax or totals by forcing a new request.
