# Development and testing

Use the [Compose guide](SELF_HOSTING.md) to run Joju without a local development environment. Run the commands below from the repository root in a clean checkout. Use disposable databases and a test inbox.

## Run Flask locally

Install Python 3.14 and the [native libraries for WeasyPrint](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html). On Windows, install `mingw-w64-ucrt-x86_64-pango` using MSYS2 UCRT64 and set `WEASYPRINT_DLL_DIRECTORIES` to its bin directory if needed. The [Dockerfile](../Dockerfile) lists the Linux libraries and fonts.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python tools/configure.py
python run.py
```

In Windows PowerShell, use `python -m venv .venv` and `.\.venv\Scripts\Activate.ps1` for the first two commands.

Open [the development server](http://127.0.0.1:5050). The launcher migrates the local SQLite database in `instance/` and seeds a sample workspace when `DEMO_MODE=true`. To use PostgreSQL, set `DATABASE_URL` to a separate development database before running the launcher.

## Rebuild assets

The repository includes the compiled web assets. After editing templates or frontend dependencies, use Node.js 22 and run `npm ci` followed by `npm run build`. Keep the [third-party notices](../THIRD_PARTY.md) in sync.

If you change the [wordmark](../app/static/brand/joju.svg), [icon](../app/static/brand/icon.svg) or [share card](../tools/share.svg), run `python tools/brand.py` with Chromium installed to regenerate the website images.

## Verify changes

Stop the development server. In the activated environment, check the dependencies, run the test suite and compare the migrated schema with the models.

```sh
python -m pip check
python -m playwright install chromium
python -m pytest -q -ra
python -m flask --app app db check
```

- The default suite uses temporary databases and local mail fixtures. For PostgreSQL backend tests set `TEST_DATABASE_URL` to a disposable `postgresql+psycopg://` database whose role can create and drop isolated schemas.
- Check skipped integration tests. The [API examples](API.md) include workflows that require additional runtimes, including PHP, PowerShell, Node.js and Newman.
- Rehearse upgrades and restores on disposable copies using the [backup guide](BACKUPS.md). Compare document counts, balances, invoice numbers, attachments and workspace permissions.
- On a test installation, run `python tools/check_launch.py https://billing.example.org` with your own HTTPS origin. Check [sign-in](OIDC.md), mail delivery, restricted roles and the integrations you enable separately.

## Invoice checks

- **Amounts** — Use decimal strings. Each discounted line rounds half up to the currency's minor unit. Joju allocates invoice discounts across tax groups and rounds each group once. Shipping follows tax. Compare the preview, final PDF and reports after partial payments, credit notes and refunds.
- **Drafts** — Confirm retries preserve the invoice number and stale edits cannot replace newer versions. Verify that changes to a catalogue item leave issued documents intact.
- **PDFs** — Check repeated headings and included attachments on multipage documents. Verify Swiss QR references and the amount payable against the invoice and any reminder. See the [SIX QR-bill guidelines](https://www.six-group.com/dam/download/banking-services/standardization/qr-bill/ig-qr-bill-v2.4-en.pdf).
- **Delivery** — Inspect recipients, private copies, PDF attachments, link expiry and retries using test recipients. Confirm a second run of scheduled work cannot duplicate invoices or reminders.
