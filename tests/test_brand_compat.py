"""Local database and development demo compatibility, using isolated files only."""

import pytest
from flask import Flask
from flask_migrate import downgrade, upgrade

from app import create_app
from app.extensions import db
from app.models import BusinessProfile, Invoice, Organization, Product, TaxRate, User
from app.projects import Project, TimeEntry
from app.services import new_business


def test_upgrade_populated_workspace_keeps_linked_records_and_cloud_disabled(tmp_path):
    app = create_app({"TESTING": True, "RATELIMIT_ENABLED": False,
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'upgrade.db'}"})
    with app.app_context():
        try:
            upgrade(revision="5db2980cced8")
            with db.engine.begin() as connection:
                assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
                connection.exec_driver_sql(
                    "INSERT INTO organizations (id, name, created_at) VALUES (3,'Atelier',CURRENT_TIMESTAMP)")
                connection.exec_driver_sql(
                    "INSERT INTO business_profiles (id, organization_id, details, created_at) "
                    """VALUES (17, 3, '{"currency":"CHF"}', CURRENT_TIMESTAMP)""")
            upgrade()
            assert db.session.get(Organization, 3).receipt_ai is False
            assert db.session.execute(db.text(
                "SELECT organization_id, details FROM business_profiles WHERE id=17"
            )).one() == (3, '{"currency":"CHF"}')
            assert not db.session.execute(db.text("PRAGMA foreign_key_check")).all()
        finally:
            db.session.remove()
            db.engine.dispose()


def test_number_series_migration_retains_billed_time_and_existing_documents(tmp_path):
    app = create_app({"TESTING": True, "RATELIMIT_ENABLED": False, "DEMO_MODE": True,
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'series.db'}"})
    with app.app_context():
        try:
            upgrade()
            seed(app)
            invoice = Invoice.query.filter_by(number="INV-1048").one()
            project = Project(organization_id=invoice.organization_id, name="Atelier")
            db.session.add(project)
            db.session.flush()
            db.session.add(TimeEntry(organization_id=invoice.organization_id, project_id=project.id,
                                     user_id=User.query.one().id, seconds=900, day=invoice.issue_date,
                                     invoice_id=invoice.id))
            profile = BusinessProfile.query.one()
            profile.details = {k: v for k, v in profile.details.items() if k != "quote_prefix"}
            _, oid = new_business("Alex", "Blank", "blank@example.test", "long-password")
            fresh = BusinessProfile.query.filter_by(organization_id=oid).one()
            fresh.details = {"prefix": "INV-"}
            db.session.add(Product(organization_id=oid, name="Sample", description="", unit="", price=1, tax=0))
            db.session.commit()
            db.session.remove()
            downgrade(revision="6574942793a1")
            upgrade()
            assert db.session.execute(db.text("PRAGMA foreign_keys")).scalar() == 1
            assert not db.session.execute(db.text("PRAGMA foreign_key_check")).all()
            preserved = db.session.get(Invoice, TimeEntry.query.one().invoice_id)
            assert preserved.number == "INV-1048"
            assert db.session.get(Product, preserved.items[0].product_id).name == preserved.items[0].name
            active = BusinessProfile.query.filter_by(organization_id=preserved.organization_id).one()
            assert active.details["prefix"] == "INV-" and active.details["quote_prefix"] == "QUO-"
            assert BusinessProfile.query.filter_by(organization_id=oid).one().details["prefix"] == ""
            assert Product.query.filter_by(organization_id=oid).one().tax is None
            assert not TaxRate.query.filter_by(is_default=True).count()
        finally:
            db.session.remove()
            db.engine.dispose()


def test_instance_selection_preserves_files_and_explicit_database(monkeypatch, tmp_path):
    monkeypatch.setattr(Flask, "auto_find_instance_path", lambda self: str(tmp_path))
    monkeypatch.setattr("app.load_dotenv", lambda: None)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    def configured():
        app = create_app({"TESTING": True, "RATELIMIT_ENABLED": False})
        return app.config["SQLALCHEMY_DATABASE_URI"]

    assert configured() == "sqlite:///joju.db"
    legacy = tmp_path / "folio.db"
    legacy.write_bytes(b"untouched legacy database")
    assert configured() == "sqlite:///folio.db"
    assert not (tmp_path / "joju.db").exists()
    current = tmp_path / "joju.db"
    current.write_bytes(b"untouched new database")
    assert configured() == "sqlite:///joju.db"
    monkeypatch.setenv("DATABASE_URL", "sqlite:///custom.db")
    assert configured() == "sqlite:///custom.db"
    assert legacy.read_bytes() == b"untouched legacy database"
    assert current.read_bytes() == b"untouched new database"


@pytest.fixture
def isolated():
    app = create_app({
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "TESTING": True, "DEMO_MODE": True,
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False,
    })
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.engine.dispose()


def seed(app):
    result = app.test_cli_runner().invoke(args=["seed-demo"])
    assert result.exit_code == 0, result.exception


@pytest.mark.parametrize("address,password", [
    ("demo@joju.test", "JojuDemo!2026"),
    ("demo@folio.test", "FolioDemo!2026"),
])
def test_seed_restart_and_sign_in(isolated, address, password):
    seed(isolated)
    with isolated.app_context():
        account = User.query.one()
        assert account.email == "demo@joju.test"
        if address != account.email:
            # Recreate the previous seed's credentials, retaining its audit history.
            account.email = address
            account.set_password(password)
        Invoice.query.filter_by(number="INV-1048").one().options = {"notes": "Preserve this edit"}
        db.session.commit()
    seed(isolated)
    with isolated.app_context():
        assert User.query.one().email == address
        assert Organization.query.one().name == "Forma Studio"
        assert Invoice.query.count() == 9
        assert Invoice.query.filter_by(number="INV-1048").one().options["notes"] == "Preserve this edit"
    client = isolated.test_client()
    assert client.post("/login", data={"demo": "1"}).status_code == 302
    assert client.get("/").location == "/invoices/8/edit"
    client.post("/logout")
    isolated.config["DEMO_MODE"] = False
    assert client.post("/login", data={"demo": "1"}).status_code == 401
    assert client.post("/login", data={"email": address, "password": password}).status_code == 302


@pytest.mark.parametrize("address", ["demo@joju.test", "demo@folio.test"])
def test_reserved_address_never_grants_demo_access_to_unrelated_users(isolated, address):
    client = isolated.test_client()
    response = client.post("/register", data={
        "name": "Customer", "company": "Example", "email": address.upper(), "password": "private-account",
    })
    assert response.status_code == 422
    with isolated.app_context():
        new_business("Customer", "Example", address, "private-account")
        db.session.commit()
    assert client.post("/login", data={"demo": "1"}).status_code == 401
    assert client.get("/api/profile").status_code == 401
    assert client.post("/login", data={"email": address, "password": "private-account"}).status_code == 302
    assert client.get("/api/profile").json["name"] == "Example"


def test_changed_demo_password_disables_shortcut(isolated):
    seed(isolated)
    with isolated.app_context():
        User.query.one().set_password("updated-password")
        db.session.commit()
    client = isolated.test_client()
    assert client.post("/login", data={"demo": "1"}).status_code == 401
    assert client.post("/login", data={"email": "demo@joju.test", "password": "updated-password"}).status_code == 302


def test_sqlite_schema_check_reads_inline_delete_rule_and_reports_drift(tmp_path):
    app = create_app({"TESTING": True, "RATELIMIT_ENABLED": False,
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'schema.db'}"})
    with app.app_context():
        try:
            upgrade()
            cli = app.test_cli_runner()
            result = cli.invoke(args=["db", "check"])
            assert result.exit_code == 0, result.output
            with db.engine.begin() as connection:
                assert not connection.exec_driver_sql("PRAGMA foreign_key_check").all()
                connection.exec_driver_sql("ALTER TABLE webhook_endpoints DROP COLUMN api_key_id")
                connection.exec_driver_sql("ALTER TABLE webhook_endpoints ADD COLUMN api_key_id INTEGER "
                                           "REFERENCES api_keys(id) ON DELETE RESTRICT")
            drift = cli.invoke(args=["db", "check"])
            assert drift.exit_code != 0
            assert "webhook_endpoints" in drift.output and "api_key_id" in drift.output
        finally:
            db.session.remove()
            db.engine.dispose()
