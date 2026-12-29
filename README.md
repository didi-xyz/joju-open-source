# Joju

Self-hosted invoicing and business management for Swiss freelancers and small businesses.

Turn quotes and billable hours into Swiss QR invoices. Match bank payments, follow up on overdue invoices, scan receipts and prepare payslips. Joju is available in German, French, Italian and English.

## Try it locally

Install Docker with Compose v2 and Python 3. From a fresh checkout, run these commands.

```sh
python3 tools/configure.py
docker compose config --quiet
docker compose up --build -d
```

On Windows, use `python` in place of `python3`. The setup script creates a private `.env` and leaves existing settings untouched.

Open [Joju](http://127.0.0.1:8000) and choose **Try the demo** to explore a sample company, or [create a one-off invoice](http://127.0.0.1:8000/free). Use sample data only. Run `docker compose down` to stop the services and keep the database.

## Run your own installation

Follow the [self-hosting guide](docs/SELF_HOSTING.md) before using real data. It covers production configuration, HTTPS, email, PostgreSQL, Redis and upgrades. Review the [security guidance](SECURITY.md) and [test a backup restore](docs/BACKUPS.md).

## Documentation

- [Using Joju](docs/USER_GUIDE.md)
- [API and integrations](docs/API.md)
- [Optional Google and Microsoft sign-in](docs/OIDC.md)
- [Development and testing](docs/DEVELOPMENT.md)

Joju is a hobby project distributed under the [MIT licence](LICENSE). Check calculations and documents before use. See [third-party notices](THIRD_PARTY.md) for bundled assets.
