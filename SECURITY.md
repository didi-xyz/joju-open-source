# Security

## Reporting a concern

For a problem with an installation, use its **Privacy → Contact → Security concern** form. Where the form is disabled, use the operator’s monitored address. The form asks only for an email address and topic. Wait for a reply before sharing a redacted description, affected version and steps using synthetic data. Never include credentials, customer files or private links. Avoid publishing a vulnerability or private data in an issue.

Each operator manages support and incident response for their installation.

## Before handling real records

- Follow [the deployment instructions](SELF_HOSTING.md). Set the exact public HTTPS origin. Configure proxy trust only when direct access is blocked and the proxy replaces forwarding headers.
- Keep PostgreSQL and Redis on private networks. Separate the application role from the bootstrap administrator. Patch the OS, database and application dependencies. Monitor storage, expiring certificates and failed jobs.
- Store secrets separately from the checkout. Protect `SECRET_KEY`, `MAILBOX_KEY`, database credentials, recovery codes and backups. Losing the mailbox encryption key can make stored logins unusable. Plan a migration before rotating it.
- Enrol the owner with MFA, grant staff only the modules they need and review access regularly. The administrative email is separate from any public contact. Check the contact inbox frequently.
- Use a scoped key for each integration. Verify the destination, company and environment before using real credentials. Restrict outbound traffic to the providers you use. Review SMTP, IMAP, OCR, OAuth, webhook and third-party processor settings before enabling them.
- Exclude query strings, private link paths, message contents and credentials from logs and analytics. Verify tenant isolation and account removal with disposable workspaces. Test a [restore](BACKUPS.md), including encrypted mailbox credentials and deletion handling.

## Protect your installation

Keep deployment settings, credentials, backups, uploads, logs and database files outside version control. Use synthetic records when sharing examples or reproducing a problem. Check the staged changes before committing, including generated files and archives.

If credentials were ever exposed, revoke or rotate them at their issuer and review access. Removing a file from the latest snapshot cannot invalidate copies or earlier commits.
