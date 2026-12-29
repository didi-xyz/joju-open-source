"""Rehearse a Joju restore on a private, disposable PostgreSQL 17 cluster."""

import argparse
from contextlib import contextmanager
from hashlib import file_digest, sha256
from io import BytesIO
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from time import monotonic

import psycopg
from psycopg import sql
from alembic.config import Config
from alembic.script import ScriptDirectory


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class Failed(Exception):
    """A message safe to display without credentials or database contents."""


def require(condition, message):
    if not condition:
        raise Failed(message)


class LocalPostgres:
    """Accept no service addresses or existing database names from the caller."""

    def __init__(self, directory, binaries):
        self.directory = directory
        self.binaries = binaries
        self.data = directory / "cluster"
        self.password = secrets.token_hex(24)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    def run(self, tool, *args):
        executable = self.binaries / (tool + (".exe" if os.name == "nt" else ""))
        env = dict(os.environ, PGHOST="127.0.0.1", PGPORT=str(self.port), PGUSER="joju_verify")
        if tool in {"pg_dump", "pg_restore"}:
            env["PGPASSWORD"] = self.password
        process = subprocess.run(
            [str(executable), *args], cwd=self.directory, env=env, stdin=subprocess.DEVNULL,
            # A server spawned by pg_ctl can inherit pipe handles on Windows.
            stdout=subprocess.PIPE if tool == "postgres" else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        require(process.returncode == 0, f"{tool} failed (exit {process.returncode}).")
        return process.stdout

    @contextmanager
    def server(self):
        version = self.run("postgres", "--version").decode().strip()
        require(re.search(r"\b17\.", version), "Choose PostgreSQL 17 server and client tools.")
        admin = secrets.token_hex(24)
        secret = self.directory / "init-password"
        secret.write_text(admin + "\n", encoding="ascii")
        self.run("initdb", "-D", self.data, "-U", "verify_admin", "--pwfile", secret,
                 "-A", "scram-sha-256", "--encoding=UTF8", "--locale=C")
        secret.unlink()
        with (self.data / "postgresql.conf").open("a", encoding="ascii") as config:
            config.write(f"\nlisten_addresses = '127.0.0.1'\nport = {self.port}\nunix_socket_directories = ''\n")
        pid = self.data / "postmaster.pid"
        try:
            self.run("pg_ctl", "-D", self.data, "-l", self.directory / "server.log", "-w", "start")
            with psycopg.connect(host="127.0.0.1", port=self.port, user="verify_admin", password=admin,
                                 dbname="postgres", autocommit=True, connect_timeout=5) as db:
                path = db.execute("SHOW data_directory").fetchone()[0]
                require(Path(path).resolve() == self.data, "Unexpected database cluster.")
                db.execute(sql.SQL("CREATE ROLE joju_verify LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}")
                           .format(sql.Literal(self.password)))
                db.execute("CREATE DATABASE source OWNER joju_verify TEMPLATE template0")
                db.execute("CREATE DATABASE restored OWNER joju_verify TEMPLATE template0")
            print(f"Started isolated {version} with a non-superuser database owner.")
            yield
        finally:
            if pid.exists():
                self.run("pg_ctl", "-D", self.data, "-m", "fast", "-w", "stop")
            require(not pid.exists(), "The disposable server did not stop.")

    def connect(self, name):
        return psycopg.connect(host="127.0.0.1", port=self.port, user="joju_verify",
                               password=self.password, dbname=name, connect_timeout=5)

    @contextmanager
    def application(self, name):
        from app import create_app
        from app.extensions import db

        url = f"postgresql+psycopg://joju_verify:{self.password}@127.0.0.1:{self.port}/{name}"
        app = create_app({
            "SQLALCHEMY_DATABASE_URI": url, "SECRET_KEY": secrets.token_hex(32),
            "TESTING": True, "RATELIMIT_ENABLED": False, "WTF_CSRF_ENABLED": False,
            "SMTP_HOST": None, "OPENAI_API_KEY": None,
        })
        try:
            yield app
        finally:
            with app.app_context():
                db.engine.dispose()


def checked(response, status=200):
    require(response.status_code == status, f"Synthetic application request returned HTTP {response.status_code}.")
    return response


def statement(invoice):
    xml = (ROOT / "app/static/api/camt-example.xml").read_bytes()
    sample = xml.replace(b"100.00", b"40.00").replace(b"2026-01-13", invoice["issue_date"].encode())
    return {"file": (BytesIO(sample), "example.xml")}


def populate(pg, credentials):
    from unittest.mock import patch
    from flask_migrate import upgrade
    from weasyprint import HTML

    with pg.application("source") as app:
        with app.app_context():
            upgrade(directory=str(ROOT / "migrations"))
            from app.production import database_size
            require(database_size(), "Database storage check failed.")
        c = app.test_client()
        from app.agreements import edition
        with patch("app.verification.send_code", return_value=True) as outbox:
            start = checked(c.post("/register?lang=en", data={
                "accept_terms": edition(),
                **credentials, "name": "Alex", "company": "Synthetic AG",
            }), 302)
        require(start.location.startswith("/verify-email") and outbox.call_count == 1,
                "Registration did not request email verification.")
        checked(c.post(start.location, data={"code": outbox.call_args.args[1]}), 302)
        rates = [checked(c.post("/api/tax-rates", json={"name": name, "rate": rate}), 201).json["id"]
                 for name, rate in (("Example A", "5"), ("Example B", "3.1"))]
        checked(c.put("/api/tax-rates", json={"default_ids": rates}))
        address = {"address": "Musterweg 1", "postal_code": "8001", "city": "Zürich", "country": "CH"}
        checked(c.put("/api/profile", json={
            **address, "iban": "CH9300762011623852957", "branding": {"swiss_qr": True},
        }))
        buyer = checked(c.post("/api/customers", json={**address, "name": "Example Buyer"}), 201).json
        invoice = checked(c.post("/api/invoices", json={"client_id": "backup-test"}), 201).json
        path = f"/api/invoices/{invoice['id']}"
        checked(c.put(path, json={"version": invoice["version"], "customer": buyer,
                                  "items": [{"name": "Design", "price": "100"}]}))
        sheet = HTML(string="<p>Sample timesheet</p>").write_pdf()
        attached = checked(c.post(path + "/attachments", data={"file": (BytesIO(sheet), "work.pdf")})).json
        checked(c.post(path + "/issue", json={"version": attached["version"]}))
        review = checked(c.post("/api/bank-imports/preview", data=statement(invoice))).json
        require(review["rows"][0]["status"] == "partial", "Bank reference did not match.")
        checked(c.post("/api/bank-imports/confirm", data={**statement(invoice), "token": review["token"]}), 201)
        issued = checked(c.get(path)).json
        require(issued["state"] == "issued" and issued["totals"]["balance"] == "68.10", "Unexpected balance.")
        checked(c.post(path + "/reminders", json={
            "level": 1, "version": issued["version"], "body": "Synthetic payment reminder", "fee": "5.00",
        }), 201)
        issued = checked(c.get(path)).json
        require(issued["totals"]["balance"] == "73.10", "Unexpected reminder balance.")
        evidence = HTML(string="<p>Alpine Office Supplies<br>12.04.2024<br>Total CHF 35.50</p>").write_pdf()
        receipt = checked(c.post("/api/receipts", data={"file": (BytesIO(evidence), "slip.pdf")}), 201).json["receipt"]
        files = {
            attached["attachments"][0]["url"]: None,
            f"/receipts/{receipt['id']}/original": sha256(evidence).digest(),
        }
        # Joju rebuilds PDF attachments at upload, while the receipt must match the input byte for byte.
        for url, original in files.items():
            digest = sha256(checked(c.get(url)).data).digest()
            require(original is None or original == digest, "Receipt upload changed.")
            files[url] = digest
        checked(c.put("/api/profile", json={"quote_prefix": "OFF-", "quote_terms": 14, "quote_next_number": 120}))
        quote = checked(c.post("/api/invoices", json={"client_id": "backup-quote", "kind": "quote"}), 201).json
        require(quote["number"] == "OFF-0120" and quote["terms"] == 14, "Quote settings not applied.")
        quote_path = f"/api/invoices/{quote['id']}"
        saved = checked(c.put(quote_path, headers={"X-Joju-Autosave": "1"}, json={
            "version": quote["version"], "customer": buyer, "discount_type": "percent", "discount": "15",
            "items": [{"name": "Hours", "price": "100", "tax": "0"}],
        })).json
        require(saved["totals"]["total"] == "85.00", "Quote discount not applied.")
        final = checked(c.post(quote_path + "/issue", json={"version": saved["version"]})).json
        checked(c.post(quote_path + "/mark-sent", json={"version": final["version"]}))
        employee = checked(c.post("/api/payroll/employees", json={
            "name": "Synthetic Employee", "salary": "5000", "language": "de",
        }), 201).json
        run = {"month": "2026-01", "entries": [{"employee_id": employee["id"]}]}
        review = checked(c.post("/api/payroll/preview", json=run)).json
        checked(c.post("/api/payroll/confirm", json={**run, "token": review["token"]}), 201)
        checked(c.post("/api/payroll/generate", json={
            "employee_id": employee["id"], "start": "2024-10-01", "end": "2024-10-17",
            "pay_type": "hourly", "hours": "50", "hourly_rate": "60",
            "deductions": [{"label": "Synthetic deduction", "kind": "fixed", "value": "25"}],
        }))
        checked(c.post("/api/expenses", json={
            "label": "Synthetic rent", "category": "premises", "start_date": "2026-01-31",
            "amount": "1200", "currency": "CHF", "frequency": "monthly",
        }), 201)
        return path, issued, files, quote_path


def check_login_and_files(pg, credentials, path, invoice, files, quote_path):
    from pypdf import PdfReader

    with pg.application("restored") as app:
        c = app.test_client()
        checked(c.post("/login", data=credentials), 302)
        require(checked(c.get("/api/profile")).json["role"] == "owner", "Owner access failed.")
        require(checked(c.get(path)).json == invoice, "Restored invoice or payment differs.")
        payroll = checked(c.get("/api/payroll?month=2026-01")).json
        salary, = payroll["payslips"]
        slip = PdfReader(BytesIO(checked(c.get(f"/payroll/{salary['id']}.pdf")).data))
        require(salary["cost"] == "5320.00" and salary["net"] == "4680.00" and
                "Synthetic Employee" in slip.pages[0].extract_text(), "Restored salary differs.")
        expenses = checked(c.get("/api/expenses?month=2026-02&currency=CHF")).json
        require(expenses["total"] == "1200" and expenses["rows"][0]["day"] == "2026-02-28",
                "Restored recurring expense differs.")
        history = checked(c.get(f"/api/payroll/employees/{salary['employee_id']}/history")).json
        standalone, = [entry for entry in history if entry.get("generated")]
        pdf = checked(c.get(f"/payroll/generated/{standalone['id']}.pdf"))
        require(standalone["net"] == "2975.00" and
                "Synthetic deduction" in PdfReader(BytesIO(pdf.data)).pages[0].extract_text(),
                "Restored historical hourly payslip differs.")
        print("Restored payroll, historical hourly PDF, employee statement and recurring expense passed.")
        history = checked(c.get("/api/bank-imports")).json
        check = checked(c.post("/api/bank-imports/preview", data=statement(invoice))).json
        require(len(history) == 1 and history[0]["applied_count"] == 1
                and check["rows"][0]["status"] == "duplicate", "Bank import history or duplicate guard differs.")
        require(len(invoice["items"][0]["taxes"]) == 2
                and sum(t["is_default"] for t in checked(c.get("/api/tax-rates")).json) == 2,
                "Restored tax selections differ.")
        letter = checked(c.get(path + "/reminders")).json["history"][0]
        letter_pdf = PdfReader(BytesIO(checked(c.get(letter["pdf_url"])).data))
        require(letter["balance"] == "73.10" and "Synthetic payment reminder" in letter_pdf.pages[0].extract_text(),
                "Restored reminder fee or letter differs.")
        reference = invoice["payment_reference"]
        require(reference["type"] == "SCOR" and reference["number"] == invoice["number"]
                and reference["display"] in letter_pdf.pages[-1].extract_text(),
                "Restored reminder reference differs.")
        quote = checked(c.get(quote_path)).json
        require(quote["delivery_status"] == "sent" and quote["totals"]["total"] == "85.00"
                and checked(c.get("/api/profile")).json["quote_next_number"] == 121,
                "Restored quote, delivery status or numbering differs.")
        require(checked(c.post(quote_path + "/email-draft", json={})).mimetype == "message/rfc822",
                "Restored quote email draft unavailable.")
        for url, expected in files.items():
            require(sha256(checked(c.get(url)).data).digest() == expected, "Restored file hash differs.")
        pdf = PdfReader(BytesIO(checked(c.get(path.removeprefix("/api") + "/pdf")).data))
        require(len(pdf.pages) == 2 and "Sample timesheet" in pdf.pages[1].extract_text()
                and reference["display"] in pdf.pages[0].extract_text(),
                "Restored PDF is missing its attachment or payment reference.")
        print("Restored login, invoice, taxes, payment, QR reference, reminder, both file hashes, PDF, quote, numbering and email draft passed.")


def inspect_database(pg, name, synthetic):
    from app.extensions import db as models

    # App construction imports every model without sending requests to the restored database.
    with pg.application(name):
        expected_tables = set(models.metadata.tables) | {"alembic_version"}
    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    head = ScriptDirectory.from_config(config).get_current_head()
    with pg.connect(name) as db:
        db.execute("SET TRANSACTION READ ONLY")
        tables = {name for name, in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
        require(tables == expected_tables, "Unexpected or missing public tables.")
        require(db.execute("SELECT version_num FROM public.alembic_version").fetchall() == [(head,)],
                "Migration revision differs from this checkout.")
        require(not db.execute("SELECT 1 FROM public.receipts WHERE encode(sha256(content),'hex') <> digest LIMIT 1")
                .fetchone(), "A receipt is corrupt.")
        counts = {}
        for table in sorted(tables):
            ident = sql.Identifier("public", table)
            counts[table] = db.execute(sql.SQL("SELECT count(*) FROM {}").format(ident)).fetchone()[0]
        print(f"{name} at {head}, {len(counts)} tables, {sum(counts.values())} rows, "
              f"attachments={counts['attachments']}, receipts={counts['receipts']}.")
        if synthetic:
            # Compare every row, including account hashes, before login adds another audit event.
            return {table: db.execute(sql.SQL(
                "SELECT sha256(convert_to(to_jsonb(t)::text, 'UTF8')) FROM {} t ORDER BY 1"
            ).format(sql.Identifier("public", table))).fetchall() for table in sorted(tables)}


def copy_checked(archive, checksum, backup):
    require(archive.is_file(), "Choose an existing archive file.")
    shutil.copyfile(archive, backup)
    with backup.open("rb") as stream:
        require(stream.read(5) == b"PGDMP", "Expected a PostgreSQL custom-format archive.")
        stream.seek(0)
        digest = file_digest(stream, "sha256").hexdigest()
    require(secrets.compare_digest(digest, checksum.lower()), "Archive SHA-256 mismatch.")


def verify(pg, backup, synthetic):
    if synthetic:
        credentials = {"email": "owner@example.test", "password": secrets.token_hex(18)}
        sample = populate(pg, credentials)
        baseline = inspect_database(pg, "source", True)
        pg.run("pg_dump", "--no-password", "--format=custom", "--file", backup, "--dbname=source")
    with pg.connect("restored") as target:
        require(not target.execute("SELECT 1 FROM pg_tables WHERE schemaname='public'").fetchone(),
                "Refusing to restore over an existing database.")
    pg.run("pg_restore", "--no-password", "--single-transaction", "--exit-on-error",
           "--no-owner", "--no-privileges", "--dbname=restored", backup)
    actual = inspect_database(pg, "restored", synthetic)
    if synthetic:
        require(actual == baseline, "The restored rows differ from the synthetic source.")
        check_login_and_files(pg, credentials, *sample)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, help="Trusted PostgreSQL 17 binary directory (defaults to PATH)")
    parser.add_argument("--archive", type=Path, help="Trusted Joju custom-format dump instead of synthetic records")
    parser.add_argument("--sha256", help="Expected archive digest from a trusted manifest")
    args = parser.parse_args()
    if ((args.archive is None) != (args.sha256 is None)
            or (args.sha256 is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", args.sha256))):
        parser.error("Supply both --archive and --sha256, or neither.")
    if not args.pg_bin:
        binary = shutil.which("pg_ctl")
        require(binary, "Use --pg-bin to select the PostgreSQL 17 binary directory.")
        args.pg_bin = Path(binary).parent

    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", FLASK_SKIP_DOTENV="1", APP_ENV="testing",
                      DATABASE_URL="sqlite://", RATELIMIT_STORAGE_URI="memory://", TRUST_PROXY="false")
    start = monotonic()
    with tempfile.TemporaryDirectory(prefix="joju-check-") as scratch:
        pg = LocalPostgres(Path(scratch).resolve(), args.pg_bin.resolve())
        backup = pg.directory / "input.dump"
        if args.archive:
            copy_checked(args.archive, args.sha256, backup)
        with pg.server():
            verify(pg, backup, args.archive is None)
    print(f"PASS in {monotonic() - start:.1f}s. Temporary server stopped and scratch directory removed.")


if __name__ == "__main__":
    try:
        main()
    except Failed as exc:
        sys.exit(f"FAIL. {exc}")
    except Exception as exc:
        # A database or restore error can contain credentials or private rows.
        sys.exit(f"FAIL. {type(exc).__name__}. Check the prerequisites and backup runbook.")
