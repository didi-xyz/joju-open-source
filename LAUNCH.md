# Deploy Joju on Render

For a server you manage yourself, use [Docker Compose](SELF_HOSTING.md). The [Render Blueprint](render.yaml) is a paid example with a Docker web service, PostgreSQL 17 and Redis-compatible Key Value in Frankfurt. Check the [current prices](https://render.com/pricing), storage, backups and mail costs for your own deployment.

## If you already run Joju

**Before syncing or deploying**, turn off Blueprint Auto Sync and review the change plan in the correct workspace. Web service auto-deploy and [Blueprint sync](https://render.com/docs/infrastructure-as-code#disabling-automatic-sync) are separate settings. Back up the database and environment securely. Verify a restore with the release that created the backup.

- Render [skips `sync: false` variables on updates](https://render.com/docs/blueprint-spec#prompting-for-secret-values). Add the new operator settings and reviewed edition below directly on the existing web service. Use [Save only](https://render.com/docs/configure-environment-variables#setting-environment-variables) to stage them for your next deployment. Keep the existing origin, owner email, mail settings and database connections.
- Preserve `SECRET_KEY` and the existing `MAILBOX_KEY`. If the latter was never set, **leave it unset**. Adding a fresh value would stop Joju reading existing company mailbox credentials encrypted using the original secret.
- Manage the custom domain on the web service. Confirm it is still attached and verify the sync plan preserves it. Stop if the plan shows a replacement, removal, new resource, region change or unexpected charge. Keep existing resource identifiers and review changes to migration scripts.

## New installation

1. Select your workspace and a tested branch of a repository you control. Avoid names that conflict with existing services or databases. Never commit environment files, backups, keys or uploaded documents.
2. Choose your public HTTPS origin and set up a verified sender for account emails. Preserve incoming mail routing. Add only the sending records specified by your mail provider.
3. Validate with `render blueprints validate render.yaml`. Create a [Blueprint](https://render.com/docs/infrastructure-as-code) using that repository and file. Review the resources, network restrictions, deployment branch and charges before approving. Disable Auto Sync for manual releases.
4. Enter the settings below at creation. The Blueprint supplies private database and rate limiter connections and generates a session secret. Save a protected recovery copy of the deployment settings and keys.

## Settings for your installation

| Variable | Value |
| --- | --- |
| `PUBLIC_URL` | Your exact HTTPS origin without a path or trailing slash. Replace `https://billing.example.org` in all examples. |
| `OPERATOR_NAME`, `OPERATOR_ADDRESS`, `OPERATOR_COUNTRY` | Public operator identity, postal address and two-letter country code. Leave `OPERATOR_WEBSITE` unset to use the public origin. |
| `OPERATOR_PROCESSING` | Public explanation of your providers, data locations and optional external processing. |
| `ADMIN_EMAIL` | Private owner mailbox for [MFA enrollment and contact requests](ADMIN.md). Optionally add `OPERATOR_CONTACT` on the service for a monitored public address. |
| `LEGAL_REVIEWED_VERSION` | Complete the [publication review](docs/legal-review.md). After approval, use the exact edition printed by the command below. |
| `MAILBOX_KEY` | Fresh installation only. Generate a separate high-entropy secret of at least 32 characters and keep it stable. |
| `SMTP_HOST`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM` | Your provider's submission server, credentials and authorized sender for verification, owner setup and invitations. Companies connect their own senders for invoices. |
| `SMTP_PORT`, `SMTP_SSL`, `SMTP_STARTTLS` | Use the combination your provider supports, e.g. `587`, `false`, `true` for STARTTLS or `465`, `true`, `false` for implicit TLS. |

Run in the matching checkout with the Python dependencies installed.

```sh
python -c "from app.agreements import edition; print(edition())"
```

## Verify before onboarding

1. Check the deployed commit and pre-deploy logs. The `release` command migrates PostgreSQL **before** checking production configuration and Redis. A failed check can leave a newer schema. Verify the private database and Key Value have no external IP access. Confirm `/healthz` returns success.
2. If the default Render hostname is enabled, run the first command below using the actual service hostname and your intended public origin. Run the second after HTTPS works on the public domain. The anonymous check covers security headers, health, localized links, API access restrictions, CSRF, invoice totals and a sample PDF.
3. For a new custom domain, record existing DNS values and follow [Render's domain instructions](https://render.com/docs/custom-domains). Use the targets shown for your service. Verify certificates, redirects and links on the intended hostname. Leave unrelated DNS records and incoming mail intact.

```sh
python tools/check_launch.py https://your-service.onrender.com --public-url https://billing.example.org
python tools/check_launch.py https://billing.example.org
```

4. On the public origin, enroll the owner, submit and close a test contact request, verify sign-up and sign-in, and confirm email delivery to a mailbox you control. The startup check cannot confirm delivery. Use sample records to check an invoice PDF with attachments, draft email and direct sending from an authorized company mailbox.
5. Run the [release checklist](CHECKLIST.md). Verify [database recovery](https://render.com/docs/postgresql-backups), encrypted off-host backups and an [isolated restore](BACKUPS.md). Monitor errors, database storage, mail failures and backup freshness.

## Rollback

Pause writes and outbound jobs while investigating. Preserve the current database. Revert application code only if it supports the active schema. For a DNS problem, restore the recorded web records if needed. Recover damaged data into a separate database and reconcile intervening transactions before switching traffic.
