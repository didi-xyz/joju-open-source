# Run Joju on your infrastructure

The [Compose project](../compose.yaml) runs the web service, PostgreSQL 17 and Redis. It publishes only the web service on the host's loopback interface. The application image builds its own assets and runs as a non-root user. You provide the server, domain, HTTPS proxy, outgoing mail and backups. No account with a particular hosting company is required.

Use Docker with Compose v2 and Python 3 for the [configuration helper](../tools/configure.py). Run the commands below from the repository root. The helper uses only the Python standard library. It refuses to replace an existing `.env`.

## Try it locally

```sh
python3 tools/configure.py
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Open [the local instance](http://127.0.0.1:8000) and use the development demo. No SMTP credentials are needed for that demo. Keep this setup private and enter sample data only. To stop it, use `docker compose down`. The named PostgreSQL volume remains available. See [development and testing](DEVELOPMENT.md) to run Flask directly.

## Start a fresh production instance

For an existing database, follow the [upgrade procedure](#upgrading-from-an-earlier-release).

Use a **fresh checkout and an empty database**. The production helper selects a separate Compose project, disables the shared demo login and generates four independent random secrets. Stop any local demo occupying the same port or choose another `PORT`.

```sh
python3 tools/configure.py --production
```

Keep `.env` out of Git, support tickets and build contexts. Limit access to the deployment account. Store a protected recovery copy. Check for exported shell variables that might override [Compose settings](https://docs.docker.com/compose/how-tos/environment-variables/envvars-precedence/). Use `docker compose config --quiet` for validation because plain `config` can print secrets.

### Configure the installation

Edit the generated `.env` before starting the containers. The [configuration template](../.env.example) lists the available settings.

| Setting | What to supply |
| --- | --- |
| `PUBLIC_URL` | The exact external origin, for example `https://billing.example.org`, without a path. Use your own hostname. Leave `OPERATOR_WEBSITE` unset. |
| `TRUST_PROXY` | Set to `true` only after configuring the single trusted proxy below. |
| `TRUSTED_COUNTRY_HEADER` | Optional. Leave blank unless your trusted proxy supplies the visitor's country as described below. |
| `OPERATOR_NAME`, `OPERATOR_ADDRESS`, `OPERATOR_COUNTRY` | Your public operator identity, postal address and two-letter country code. |
| `OPERATOR_PROCESSING` | Describe the providers and locations that handle data in your deployment. Check any optional third-party services you enable. |
| `OPERATOR_CONTACT` | Required in production. Public email address for support and privacy enquiries. Use a monitored mailbox. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, `SMTP_USERNAME`, `SMTP_PASSWORD` | Mail server, authorized sender and credentials for verification and invitations. Reserve the system sender for account email. Connect a different address for sending invoices. Use STARTTLS on port 587 by default. For implicit TLS use port 465, `SMTP_SSL=true` and `SMTP_STARTTLS=false`. |
| `LEGAL_REVIEWED_VERSION` | After reviewing the actual operator disclosures, terms and data processing agreement, enter the exact edition for this release. Find it with the command below. |

The startup check can pass without sending mail. Verify that account codes arrive before inviting users. [Google and Microsoft sign-in](OIDC.md), [MCP](MCP_OAUTH.md) and cloud receipt recognition are optional. Leave their credentials blank unless you enable them.

Keep the generated `SECRET_KEY`, `MAILBOX_KEY`, `POSTGRES_PASSWORD` and `POSTGRES_ADMIN_PASSWORD` distinct. The mailbox encryption key must survive upgrades and restores. The generated application password is hex because Compose inserts it into a PostgreSQL URL. Never rotate a database password just by changing the environment file.

### Keep integration traffic on your server

Set `PUBLIC_URL` to the external HTTPS origin before downloading scripts or configuring clients. Serve `/static/api/` through the Flask app, including behind a caching proxy. The application uses the configured origin to produce the examples, OAuth metadata, OpenAPI and Postman downloads. Clear old caches when changing the domain. Raw templates in the checkout and downloads from an unconfigured local app use the reserved `joju.invalid` domain. Never replace that value with an untrusted host.

Use your instance's `/api-docs` and a sandbox credential to test the connection. Verify the environment and company with `GET /api/connection` before permitting live writes. See [the API guide](API.md) and [security guidance](../SECURITY.md).

### Terminate HTTPS

Point the domain to the host and configure a certificate with renewal. In the HTTPS virtual host for that exact domain, proxy requests to `127.0.0.1:8000` or your chosen loopback port. Reject unknown hosts. Replace incoming forwarding headers, keep direct access to the backend blocked and avoid recording private link paths, query strings or credentials in proxy logs.

For example, use this [nginx location](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header) inside the HTTPS server block when nginx runs directly on the host at the standard HTTPS port.

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header Forwarded "";
    proxy_set_header X-Visitor-Country "";
    client_max_body_size 16m;
    proxy_read_timeout 100s;
}
```

Joju trusts one forwarded address and scheme when `TRUST_PROXY=true`. A CDN or another proxy changes that trust boundary. Review [Flask's proxy guidance](https://flask.palletsprojects.com/en/stable/deploying/proxy_fix/) before using a different topology. Production rejects plain HTTP except for the health probe.

Production accepts only the hostname in `PUBLIC_URL`, including for health checks. Redirect any aliases at the proxy.

Country hints are off by default. If your proxy determines each visitor's country, replace the empty `X-Visitor-Country` value above with the proxy variable containing that visitor's two-letter country code. Overwrite the header on every request and strip it when the country is unknown. Never pass through a client-supplied value. Then set `TRUSTED_COUNTRY_HEADER=X-Visitor-Country` and `TRUST_PROXY=true`. Joju uses the hint for public examples and editable defaults.

### Build, review and launch

```sh
docker compose config --quiet
docker compose build web
docker compose run --rm --no-deps web python -c "from app.agreements import edition; print(edition())"
```

Review the [legal text](../app/legal_text.py) and the public pages with your own configuration in a private staging environment. Follow the [operator review guide](legal-review.md). Then set `LEGAL_REVIEWED_VERSION` to the printed value. The check is a release safeguard. It cannot determine whether your policies suit your operation.

```sh
docker compose up -d
docker compose ps
docker compose exec web flask --app app check-production
curl --fail https://billing.example.org/healthz
```

Replace the example hostname in the last command. Compose runs migrations and the production checks before serving requests. If startup fails, inspect `docker compose logs --tail=80 web` locally. Do not post unredacted logs. A database connection failure, missing operator settings or an unreviewed edition will stop the release.

1. Check the public pages and links on your host. Verify that the correct public contact address appears under Privacy. Confirm that you can receive mail at that address.
2. Register with a test mailbox you control and verify the code arrives. Download a sample PDF and confirm links stay on your domain. Check that signing out blocks access to workspace data.
3. Keep `JOJU_SCHEDULER=1` for scheduled drafts, reminder processing, cleanup and webhook delivery. A separate scheduler must replace all four responsibilities if you disable it. Production disables the shared demo login. The public trial uses isolated sample workspaces.

## Upgrading from an earlier release

Before upgrading, resolve outstanding contact requests, stop writes and scheduled jobs, and [take and verify a backup](BACKUPS.md) using the current release. Set `OPERATOR_CONTACT` to a monitored public address. Check the operator name and postal address in the same configuration. Review the updated privacy notice and processing agreement and set `LEGAL_REVIEWED_VERSION` as described in the [review guide](legal-review.md). Workspace founders must accept a changed processing agreement when they next sign in.

When upgrading from a version with site-wide administration, migration [`e98c3a187a17`](../migrations/versions/e98c3a187a17_retire_site_credentials.py) permanently removes the site administrator login, MFA credentials and pending enrolments. Downgrading only recreates the empty tables. Company accounts, workspace permissions, account suspensions and audit history are preserved. The old contact inbox is unavailable. Scheduled cleanup continues to expire legacy requests after 30 days.

After reviewing the release, run `docker compose up -d --build` and repeat the [launch checks](#build-review-and-launch). The web container runs migrations before the production checks. If an upgrade fails, check the database revision before rolling back. An older application image may be incompatible with a migrated database.

## Storage and recovery

PostgreSQL holds business data, uploads, receipts and logos. The `pgdata` volume persists across container replacement. Redis holds short-lived state such as rate limits. Keep both services private. Avoid `docker compose down -v` on any installation containing data you need.

On a fresh database the [PostgreSQL initialization hook](https://github.com/docker-library/docs/tree/master/postgres#initialization-scripts) creates a separate application role. It owns its database for migrations and has no cluster administration privileges. Existing volumes skip initialization. Keep the existing Compose project name, database name, application role and credentials when upgrading. Review privileges separately on legacy installations. Adding bootstrap settings to an existing volume will not change its roles.

For example, on a POSIX host, create a custom-format backup outside the checkout in a restricted directory. Use a unique filename for every backup.

```sh
umask 077
docker compose exec -T db sh -ec 'pg_dump -U "$JOJU_DB_ROLE" -d "$POSTGRES_DB" -Fc' > "$HOME/joju-$(date -u +%Y%m%dT%H%M%SZ).dump"
```

Check the exit status before relying on a dump. Encrypt backups, keep copies off the host and schedule restore drills using [the recovery runbook](BACKUPS.md). Protect the matching secrets and release separately.
