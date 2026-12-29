# Security

## Reporting a concern

For a security issue, contact the operator of your installation privately using the address under **Privacy**. Provide the affected version and steps to reproduce the issue with synthetic data. Never include credentials, customer files or private links. Keep sensitive details out of public issues.

Each operator manages support and incident response for their installation.

## Before handling real records

- Follow [the deployment instructions](docs/SELF_HOSTING.md). Set the exact public HTTPS origin. Configure proxy trust only when direct access is blocked and the proxy replaces forwarding headers.
- Keep PostgreSQL and Redis on private networks. Separate the application role from the bootstrap administrator. Patch the OS, database and application dependencies. Monitor storage, expiring certificates and failed jobs.
- Store secrets separately from the checkout. Protect `SECRET_KEY`, `MAILBOX_KEY`, database credentials and backups. Losing the mailbox encryption key can make stored logins unusable. Plan a migration before rotating it.
- Grant staff only the workspace permissions they need. Review team access and integration keys regularly. Protect server and mailbox access with multifactor authentication.
- Use a scoped key for each integration. Verify the destination, company and environment before using real credentials. Restrict outbound traffic to the providers you use. Review SMTP, IMAP, OCR, OAuth, webhook and third-party processor settings before enabling them.
- Exclude query strings, private link paths, message contents and credentials from logs and analytics. Verify tenant isolation and account removal with disposable workspaces. Test a [restore](docs/BACKUPS.md), including encrypted mailbox credentials and deletion handling.

## Protect your installation

Keep deployment settings, credentials, backups, uploads, logs and database files outside version control. Use synthetic records when sharing examples or reproducing a problem. Check the staged changes before committing, including generated files and archives.

If credentials were ever exposed, revoke or rotate them at their issuer and review access. Removing a file from the latest snapshot cannot invalidate copies or earlier commits.
