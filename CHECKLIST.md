# Joju release checklist

Use a fresh copy of this list for each release. Record the commit, environment, migration revision, test results, skipped checks and outstanding issues privately. Keep customer records, credentials, email addresses and links with tokens out of the report.

## Rehearse the release

- [ ] Start from a clean checkout. Follow the [development setup](README.md), rebuild assets with `npm ci` and `npm run build`, install the development requirements and run `python -m pip check`.
- [ ] Use disposable databases, sample records and a test inbox. Disconnect production secrets, scheduled jobs and external delivery destinations. Set `TEST_DATABASE_URL` only to a disposable PostgreSQL database for the PostgreSQL tests.
- [ ] Install Chromium with `python -m playwright install chromium`. Run `python -m pytest -q -ra` and review every failure and skip. A passing simulated provider test still needs an authorized delivery check if you enable the provider.
- [ ] With `DATABASE_URL` pointed at a disposable target, run `python -m flask --app app db upgrade` and `python -m flask --app app db check`. Rehearse a populated upgrade separately. Check document counts, balances, numbering, attachments and permissions.
- [ ] Run `python tools/verify_backup.py` against local PostgreSQL 17 tools. Separately verify an actual, trusted backup using the [recovery runbook](BACKUPS.md). Record elapsed time, recovery point, archive digest and restored counts.

## Verify your installation

- [ ] Review the [self-hosting guide](SELF_HOSTING.md) or [Render guide](LAUNCH.md). Confirm the release uses the intended origin and database, stable secrets, shared rate limits, private storage, TLS, trusted proxy configuration and working backup alerts.
- [ ] Review [operator information and policies](docs/legal-review.md) in every supported language. Check the links, provider information and current agreement version. Complete [owner setup](ADMIN.md) and test the reply request queue with an address you control.
- [ ] Run `python tools/check_launch.py https://billing.example.org` after replacing the example URL with your origin. Check the language links, sitemap, documentation, sandbox and downloaded examples for unintended references to other installations.
- [ ] Verify registration, mailbox challenge, sign-in, logout and session expiry. For [optional identity providers](OIDC.md), check the registered callback, consent cancellation and account linking. Confirm staff, bookkeeper and owner roles have distinct permissions.
- [ ] On phone and desktop, check keyboard navigation, focus, labels, contrast, overflow, theme switching and localized text in German, French, Italian and English. Confirm the guest editor does not save invoices and separate demo sessions cannot see each other's changes.

## Check the workflows you enable

Use a dedicated test workspace. Only send to authorized recipients and test endpoints.

- [ ] Create a customer and product, save and reopen a draft, issue a quote and convert it to an invoice. Check catalogue prices, explicit zero prices, discounts, taxes, currency, rounding and a historical document after editing the product.
- [ ] Inspect a short PDF and a multipage PDF with attachments and a logo. For Swiss QR invoices verify supported currency, references, recipient and amount. Arrange independent validation before relying on payment slips.
- [ ] Check draft sharing separately from company SMTP delivery. Inspect PDF attachments, recipients, CC, BCC privacy, optional Sent copies, private link expiration and revocation. Verify failure handling without duplicating a send.
- [ ] Record a partial payment on an overdue invoice. Compare balances with reports. Test duplicate CAMT import handling, reversal, credit notes, refunds, reminder fees and exports.
- [ ] Test recurring invoices and reminders with delivery isolated. Verify a repeat run does not generate duplicates. Check scheduled cleanup and webhook delivery if enabled.
- [ ] Check receipt upload, date correction, expense linking and exports. Verify cloud processing consent and failure handling before enabling external OCR. Check billable hours, employee access, fixed and percentage deductions, allowances and historical payslip PDFs.
- [ ] Test sandbox examples, scoped and workspace permissions, idempotent retries, revocation and cross-workspace denial. Check OAuth callbacks and webhook signatures, replay and failures where applicable. Revoke any test keys.
- [ ] Confirm the rollback plan matches the migrated schema. Monitor resource usage, failed jobs, mail errors, backup age and service health after deployment.
