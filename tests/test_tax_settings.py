"""Workspace-scoped named rates, defaults and the transition from scalar taxes."""

from flask_migrate import downgrade, upgrade
from playwright.sync_api import expect
import pytest

from app import create_app
from app.extensions import db
from app.models import Membership, TaxRate
from test_backend import app, register  # noqa: F401
from test_management import workspace  # noqa: F401

RATES = "/api/tax-rates"


def add(owner, name, rate):
    response = owner.post(RATES, json={"name": name, "rate": rate})
    assert response.status_code == 201, response.text
    return response.json


def test_multiple_defaults_same_rate_and_legacy_selection(app):
    owner = register(app)
    city = add(owner, "City", "2.50")
    region = add(owner, "Region", "2.5")
    assert city["is_default"] and not region["is_default"]
    assert owner.post(RATES, json={"name": " city ", "rate": "2.500"}).status_code == 409
    selected = [city["id"], region["id"]]
    saved = owner.put(RATES, json={"default_ids": selected})
    assert saved.status_code == 200 and all(row["is_default"] for row in saved.json)
    product = owner.post("/api/products", json={"name": "Service"}).json
    assert product["tax"] == "5"
    assert product["taxes"] == [{"name": "City", "rate": "2.5"}, {"name": "Region", "rate": "2.5"}]
    assert owner.delete(f'{RATES}/{city["id"]}').status_code == 200
    assert owner.get(RATES).json == [{**region, "is_default": True}]
    assert owner.put(RATES, json={"default_ids": []}).json == [region]
    assert owner.put(RATES, json={"default_id": region["id"]}).json[0]["is_default"]
    assert not owner.put(RATES, json={"default_id": None}).json[0]["is_default"]


def test_default_validation_preserves_selection_and_other_workspaces(app):
    owner = register(app)
    other = register(app, "other@example.test")
    first = add(owner, "A", "50")
    second = add(owner, "B", "50.001")
    outside = add(other, "A", "50")
    for rates in ([first["id"], first["id"]], [first["id"], second["id"]], None, "1", [0], list(range(1, 12))):
        assert owner.put(RATES, json={"default_ids": rates}).status_code == 422
    for name, rate in [("", "5"), ("Test", ""), ("Test", "-1"), ("A\nB", "0")]:
        assert owner.post(RATES, json={"name": name, "rate": rate}).status_code == 422
    assert owner.put(RATES, json={"default_ids": [first["id"], outside["id"]]}).status_code == 404
    assert owner.delete(f'{RATES}/{outside["id"]}').status_code == 404
    assert owner.get(RATES).json == [first, second]
    assert other.get(RATES).json == [outside]
    with app.app_context():
        member = Membership.query.order_by(Membership.user_id).first()
        member.role = "editor"
        member.permissions = ["products"]
        db.session.commit()
    assert owner.get(RATES).json == [first, second]
    assert owner.post(RATES, json={"name": "C", "rate": "4"}).status_code == 403
    assert owner.put(RATES, json={"default_ids": []}).status_code == 403
    assert owner.delete(f'{RATES}/{first["id"]}').status_code == 403


def test_named_tax_migration_preserves_existing_default_and_guards_downgrade(tmp_path):
    application = create_app({"TESTING": True, "RATELIMIT_ENABLED": False,
                              "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'tax-migration.db'}"})
    with application.app_context():
        try:
            upgrade(revision="f295fcff3211")
            with db.engine.begin() as conn:
                conn.exec_driver_sql("INSERT INTO organizations (id, name, created_at) VALUES (7, 'Studio', CURRENT_TIMESTAMP)")
                conn.exec_driver_sql(
                    "INSERT INTO tax_rates (id, organization_id, name, rate, is_default, created_at) "
                    "VALUES (19, 7, 'Local', 4000, 1, CURRENT_TIMESTAMP)")
            upgrade()
            previous = db.session.get(TaxRate, 19)
            assert previous.is_default and previous.name == "Local" and previous.rate == 4
            db.session.add(TaxRate(organization_id=7, name="Regional", rate=4, is_default=True))
            db.session.commit()
            db.session.remove()
            # Flask-Migrate wraps a migration RuntimeError in a non-zero CLI exit.
            with pytest.raises(SystemExit) as refused:
                downgrade(revision="f295fcff3211")
            assert refused.value.code == 1 and "multiple defaults" in str(refused.value.__context__)
            assert TaxRate.query.filter_by(organization_id=7, is_default=True).count() == 2
            assert not db.session.execute(db.text("PRAGMA foreign_key_check")).all()
        finally:
            db.session.remove()
            db.engine.dispose()


def test_mobile_tax_defaults_persist_and_can_be_cleared(workspace, live_url):
    page = workspace
    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(live_url + "/settings#taxes")
    selected = [page.get_by_role("checkbox", name=name) for name in ("VAT 8.1%", "VAT 2.6%")]
    for checkbox in selected:
        with page.expect_response("**/api/tax-rates") as response:
            checkbox.check()
        assert response.value.status == 200
    page.reload()
    for checkbox in selected:
        expect(checkbox).to_be_checked()
    expect(page.locator(".mg-card [aria-live=polite] strong").last).to_have_text("10.7%")
    assert page.locator(".main-scroll").evaluate("el => el.scrollWidth <= el.clientWidth")
    for checkbox in selected:
        with page.expect_response("**/api/tax-rates") as response:
            checkbox.uncheck()
        assert response.value.status == 200
    assert not any(row["is_default"] for row in page.request.get(live_url + RATES).json())
