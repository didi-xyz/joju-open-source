# Joju backup and recovery

Use this runbook for PostgreSQL 17. The verifier always creates its own temporary server. It never accepts a destination database URL. A successful drill demonstrates recovery of that particular data set. Scheduling backups, copying them off the database host and monitoring failures are separate operational tasks.

## What to protect

Back up the entire Joju database. It contains all workspaces, account password hashes, encrypted company mailbox credentials, payroll data, contact requests, permissions, invoice numbers, issued document snapshots, payments, projects, audit events, links, normalized attachments and logos, and original receipt bytes with their SHA-256 digests. A receipt ZIP or an export of generated invoices alone cannot restore an account.

Keep the matching app release, migrations, fonts, deployment settings, PostgreSQL role and grant definitions, encryption keys and required secrets in separately protected storage. Invoice PDFs are regenerated. A database dump alone cannot recover the code, the runtime or its configuration. The local SQLite development database has a separate lifecycle.

Before going live, assign a recovery owner, agree on the maximum acceptable data loss and outage, and choose the backup schedule accordingly. A reasonable starting point is a daily off-host backup, a backup before each migration, and a monthly restore drill. If losing a day of transactions is unacceptable, arrange more frequent recovery points and test point-in-time recovery. Alert the owner on failed jobs, missing recovery points, failed checksums and failed rehearsals.

## Rehearse without live data

Run from a matching Joju checkout in the project Python environment with the native PDF dependencies available. Use an ordinary OS account and a trusted PostgreSQL 17 installation containing **postgres, initdb, pg_ctl, pg_dump and pg_restore**. The verifier runs on the operator's machine, outside the app container. On Windows set WEASYPRINT_DLL_DIRECTORIES in the process environment if necessary. The verifier disables dotenv loading.

~~~sh
python tools/verify_backup.py
~~~

If the binaries are outside PATH, use the local directory, for example

~~~powershell
python tools/verify_backup.py --pg-bin "C:\Program Files\PostgreSQL\17\bin"
~~~

The script starts PostgreSQL on a random loopback port with temporary credentials. It migrates an empty database, creates a synthetic owner, customer, issued invoice, bank payment, reminder with a fee, quote, attachment, purchase receipt, payslip and recurring expense through Joju, and dumps that database. It restores the archive into a second empty database under a non-superuser. It verifies the migration head, expected public tables, receipt digests and every synthetic row before a fresh login adds another audit event. It signs in, checks the balance and reminder text, compares both downloads by SHA-256 and regenerates the reminder and the invoice with its attached page. It also checks restored payroll, historical hourly pay, an employee statement and recurring expenses.

Exit status zero and the final **PASS** line indicate completion. A failure is a failed drill. Preserve the last verified recovery point. Check the binary directory, OS permissions, free space, native PDF libraries and exact release. The script suppresses raw database errors to avoid exposing private rows or credentials. On an interrupted run, identify the matching temporary directory named joju-check-* under the OS temporary location. Check the server with pg_ctl status and its exact cluster path. Stop only that disposable server before removing its directory.

## Capture and check a real recovery point

The verifier accepts [PostgreSQL custom-format archives](https://www.postgresql.org/docs/17/app-pgdump.html) created with `pg_dump -Fc`. For a managed export in another format, such as a compressed directory, use your provider’s restore procedure on an isolated instance. Renaming a file will not convert it. Check the [Render recovery options](https://render.com/docs/postgresql-backups) if applicable.

1. Use a dedicated private backup host with encrypted storage and a restricted directory outside the repository and web root. Use a database identity with read access to the complete database. Configure the PostgreSQL service name and credentials securely outside shell history. The sample assumes a previously configured libpq service called joju-backup. Confirm its database and host before capture.
2. Use a unique file name for every run. Check the exit status and review warnings. This example uses an illustrative directory and timestamp.

~~~sh
pg_dump --no-password --format=custom --dbname="service=joju-backup" --file="/private/joju-20261214T120000Z.dump"
python -c "import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1],'rb'),'sha256').hexdigest())" "/private/joju-20261214T120000Z.dump"
~~~

3. Keep the digest in an independently protected manifest with the capture time, database identity, PostgreSQL version, application release and Alembic revision. Encrypt the archive and copy it off-host with access controls and protected retention. Confirm that the recovery operator can retrieve and decrypt it. A custom-format dump is sensitive data. Avoid storing it in source control, tickets or ordinary CI logs.
4. Retrieve the archive from backup storage into encrypted scratch space on an isolated host. Allow space for the decrypted file, another private copy, the restored database and PostgreSQL temporary files. Use the release corresponding to the backup. Supply the **original manifest digest** in place of EXPECTED_SHA256.

~~~sh
python tools/verify_backup.py --archive "/private/joju-20261214T120000Z.dump" --sha256 EXPECTED_SHA256
~~~

**Only restore trusted archives.** PostgreSQL executes SQL from an archive during recovery. A checksum establishes integrity only relative to a trusted manifest. See the [PostgreSQL 17 dump safety guidance](https://www.postgresql.org/docs/17/app-pgdump.html).

Archive mode checks the private copy's SHA-256 before starting a server. It restores once into an empty database and checks public table names, the exact migration revision and every stored receipt digest. Compare the printed row totals with the recovery records. Archive mode leaves the supplied archive alone and never attempts a login with customer credentials. Independent per-attachment hash comparisons and full source-row comparisons are available in the synthetic rehearsal because it has a known baseline. Securely retire the decrypted operator copy after verification.

## Recover service

1. Isolate the failed deployment. Stop writes, outbound mail and integrations. Preserve the failed database for investigation. Choose the recovery point and record the likely window of lost writes.
2. Verify the archive as above. Provision a separate PostgreSQL instance or database with no application tables, matching encoding and locale, and recreate the intended owner and access grants. Confirm the destination name and host with a second operator when available. Keep it inaccessible to the live app until validation is complete.
3. Restore using the new database owner and [pg_restore](https://www.postgresql.org/docs/17/app-pgrestore.html). The example assumes a separate, preconfigured service named joju-recovery pointing only to that empty target.

~~~sh
pg_restore --no-password --exit-on-error --single-transaction --no-owner --no-privileges --dbname="service=joju-recovery" "/private/joju-20261214T120000Z.dump"
~~~

4. Reapply the required grants. Check the migration revision against the backed-up release before attempting any upgrade. Validate restored workspace access with an authorized test account, balances, invoice numbers and selected document downloads. Check receipts against recorded digests. Run the app's production checks with the intended configuration before switching traffic.
5. Reconcile transactions since capture, including payments, externally issued invoice numbers, user removals, revoked API keys and shared links. A restored snapshot may re-enable prior access. Resolve discrepancies before accepting new writes. Switch traffic once, verify a fresh sign-in and PDF download, then resume integrations and mail. Record elapsed recovery time, actual data loss, verification results and the next backup.
