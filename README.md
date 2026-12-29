# Joju

Joju is a self-hostable Flask application for Swiss freelancers and small businesses. Turn quotes and project hours into invoices, generate Swiss QR bills, track payments, reconcile CAMT files and send reminders. Manage receipts, expenses, employees and payslips in the same workspace.

The interface supports German, French, Italian and English. The project is maintained as a hobby. Check documents, calculations and local requirements before use. Keep independent backups.

[User guide](docs/USER_GUIDE.md) · [Self-hosting](SELF_HOSTING.md) · [API](API.md) · [Security](SECURITY.md) · [MIT licence](LICENSE)

## Try Joju locally

Install Docker with Compose v2 and Python 3. From a fresh checkout with no existing environment file, run the following commands.

```sh
python tools/configure.py
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Open [Joju on port 8000](http://127.0.0.1:8000) and choose **Try the demo** for sample data or [open the one-off invoice editor](http://127.0.0.1:8000/free). The guest editor processes data on the server and does not create a saved invoice record. Use fictional details when testing.

The helper creates a private `.env` with four independent secrets. It refuses to replace an existing file. Compose starts PostgreSQL 17, Redis and the web process on loopback. Use `docker compose down` to stop the services and keep the volume. Never point this demo at a production database.

## Run your own service

Start in a separate checkout with `python tools/configure.py --production`. Complete the [deployment guide](SELF_HOSTING.md) before starting services. It covers HTTPS, PostgreSQL roles, Redis, backups, scheduled tasks and email. Existing installations must keep their project name, database, credentials and encryption keys.

- Configure your own HTTPS `PUBLIC_URL`. Without it, generated API examples point at the reserved `joju.invalid` hostname.
- Supply the public operator identity and processing arrangements in deployment settings. Review [the legal notices and release procedure](docs/legal-review.md) before setting an approved edition.
- Configure SMTP for account verification and invitations. Each business can connect its own mailbox for customer documents. [Google or Microsoft sign-in](OIDC.md) is optional.
- Configure the [owner panel](ADMIN.md) and monitor reply requests. Review [backup and restore](BACKUPS.md) and [release checks](CHECKLIST.md). [Render](LAUNCH.md) is an optional paid deployment path.

## Integrate with Joju

Use `/api-docs` on your installation for the sandbox, scoped keys, OAuth, Workspace operations, webhooks, runnable examples and Postman downloads. Route `/static/api/` through the application. Use a separate credential per integration and confirm its company and environment before enabling writes. See [API.md](API.md) and [MCP setup](docs/MCP_OAUTH.md).

## Develop without Docker

Use Python 3.14. Install the [native libraries for WeasyPrint](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html). On Windows the MSYS2 UCRT64 package is `mingw-w64-ucrt-x86_64-pango`. Set `WEASYPRINT_DLL_DIRECTORIES` in `.env` to the installation's bin directory when needed. The Dockerfile lists the Linux libraries and fallback fonts.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe tools/configure.py
.\.venv\Scripts\python.exe run.py
```

Open [the development server](http://127.0.0.1:5050). The launcher migrates the local database and seeds the development workspace when enabled. On Linux or macOS use `.venv/bin/python` in place of the Windows interpreter path. By default the launcher uses SQLite at `instance/joju.db`. Set `DATABASE_URL` before launching for a separate PostgreSQL database. Flask accepts `postgresql+psycopg://` and rewrites the shorter PostgreSQL schemes. For direct database management use `python -m flask --app app db upgrade`, `db check` and `seed-demo` in the activated environment.

Generated CSS, icons, fonts, Alpine and decimal.js are served locally. To rebuild after changing templates or dependencies use Node with `npm ci` and `npm run build`. Tailwind provides utilities and the component styles live in `app/static`.

## Verification

Use a clean checkout with no real credentials or external database configuration. Run from the root with the virtual environment activated after migrating the local database. Install Chromium if the standard Windows Chrome installation is unavailable.

```sh
python -m playwright install chromium
python -m pytest -q
python -m flask --app app db check
```

Tests use temporary databases, a local HTTP server and a loopback capture inbox. Set `TEST_DATABASE_URL` to a disposable PostgreSQL database using the `postgresql+psycopg://` scheme to run backend tests with isolated schemas. The test role needs permission to create and drop its own schemas. Run `python -m pytest -s tests/test_editor.py` to see automated workflow timings. See [the verification checklist](CHECKLIST.md) for scope and limits.

## Data and operational notes

- **Calculations.** Monetary inputs and outputs are decimal strings. Python Decimal and PostgreSQL NUMERIC are authoritative. SQLite uses scaled integers. Each discounted line rounds once, half up, to the currency's minor unit. An invoice discount is spread proportionally across tax groups using differences of cumulative rounded allocations. Each group rounds once. Shipping is added after taxes. The browser computes provisional values with decimal.js and replaces them with the server response. No currency conversion is performed.
- **Drafts.** The server allocates invoice numbers under transaction control with a unique constraint and a creation key. Version checks prevent stale writes. The editor keeps a temporary unsaved copy in browser storage, keyed to account and draft, until the server confirms the save. It offers recovery within 24 hours for a matching version. On a shared computer, sign out and clear site data after use. File attachments require a completed upload.
- **PDFs.** The live preview is a continuous sheet. WeasyPrint paginates the same template for A4 and US Letter with repeated item headings. The full PDF includes the selected attachment pages. Logos are size-limited PNG/JPEG uploads. Shared links show the PDF, expire after 30 days, and can be revoked. A view records a GET on the public link.
- **Payment references.** New invoices use their number as the payment reference. Swiss QR-bills automatically derive an ISO 11649 RF reference for ordinary CH/LI IBANs in CHF or EUR, or a 27-digit QR reference for QR-IBANs in CHF. The invoice number remains in the additional information. Search the invoice list by the number or bank reference. Reminders keep the original reference, even after partial payments or fees. Invoices issued before this change keep their existing payment instructions.
- **Swiss QR.** Use A4, the full business address and a positive balance. Put the building number at the end of the street line. New QR invoices keep the customer on the invoice and leave the payer blank in the QR code. The payment part and receipt each include a labelled space for writing in the payer, as specified in sections 3.5.4 and 3.6.2 of the [SIX QR-bill implementation guidelines](https://www.six-group.com/dam/download/banking-services/standardization/qr-bill/ig-qr-bill-v2.4-en.pdf). Reminders follow the original invoice. Check a sample with your bank before real use, especially if your bank requires a specific grouping prefix on a QR reference.
- **Capacity.** Customer and item search in the editor returns up to 20 matches. The management lists currently fetch tenant records and filter, sort and paginate in the browser. Move these operations into paged database queries before onboarding businesses with very large histories.

## Brand assets

The [joju logo kit](app/static/brand/joju-brand.zip) includes scalable SVGs, transparent PNGs, light and single-color variants, a square avatar, icons and the link preview artwork. The wordmark uses pine green `#06463F` and coral `#FF6544`. Invoices always use the issuing business’s own design. To use joju on your own invoices, upload [joju.png](app/static/brand/joju.png) in **Settings → Business profile**.

The source files are [joju.svg](app/static/brand/joju.svg), [icon.svg](app/static/brand/icon.svg) and [share.svg](tools/share.svg). After changing them, regenerate the assets with `python tools/brand.py` in the development environment with Chrome or Playwright Chromium installed.

## Source releases

This project uses the [MIT licence](LICENSE). Keep [third-party notices](THIRD_PARTY.md) with bundled assets. Each independent service operator is responsible for its own configuration, support, user data and legal notices.

To prepare a source distribution from a Git checkout, review the staged files with `git diff --cached`, then run `python tools/package_source.py`. Inspect `output/joju-source.zip` before distribution. It contains the Git index without the repository history or untracked files. Keep private history, runtime data and deployment settings separate. See [SECURITY.md](SECURITY.md).
