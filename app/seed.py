"""Development-only sample data. Running this command twice is safe."""

from datetime import timedelta
from decimal import Decimal

import click
from flask import current_app
from flask.cli import with_appcontext
from flask_login import login_user

from .access import audit, scoped
from .auth import DEMO_CREDENTIALS, DEMO_EMAIL, DEMO_PASSWORD
from .extensions import db
from .i18n import business_today
from .models import BusinessProfile, Customer, InvoiceSequence, Payment, Product, TaxRate, User
from .services import apply_document, catalog_record, create_draft, default_data, new_business, record_issuance
from .validation import BRANDING, CUSTOMER


@click.command("seed-demo")
@with_appcontext
def seed_demo():
    if current_app.config["SESSION_COOKIE_SECURE"] and not current_app.testing:
        raise click.ClickException("The demo account is disabled in production.")
    if User.query.filter(User.email.in_(DEMO_CREDENTIALS.keys())).first():
        click.echo("The demo account already exists.")
        return
    with current_app.test_request_context("/"):
        user, oid = new_business("Alex Meyer", "Forma Studio", DEMO_EMAIL, DEMO_PASSWORD, branding=BRANDING)
        login_user(user)
        profile = scoped(BusinessProfile).one()
        profile.details = {
            **profile.details, "prefix": "INV-", "quote_prefix": "QUO-",
            "address": "Limmatstrasse 42", "city": "Zürich", "postal_code": "8005",
            "logo": "/static/forma.png", "email": "hello@forma.test", "website": "forma.test",
            "phone": "+41 44 555 01 62", "bank": "Zürcher Kantonalbank",
            "iban": "CH93 0076 2011 6238 5295 7", "bic": "ZKBKCHZZ80A",
            "tax_id": "CHE-123.456.789 MWST", "notes": "Thank you for your business!",
        }
        scoped(InvoiceSequence).filter_by(kind="invoice").one().value = 1040
        clients = [
            ("Nordlicht AG", "Lena Keller", "lena@nordlicht.test", "Seefeldstrasse 27", "8008", "Zürich"),
            ("Alpine Labs", "Marco Rossi", "marco@alpinelabs.test", "Via Nassa 14", "6900", "Lugano"),
            ("Atelier Linden", "Nina Baumann", "nina@linden.test", "Kramgasse 9", "3011", "Bern"),
            ("Kern & Partner", "Leon Kern", "leon@kern.test", "Bahnhofstrasse 44", "6300", "Zug"),
            ("Meridian Systems", "Jan Graf", "jan@meridian.test", "Spitalstrasse 8", "4056", "Basel"),
            ("Vera Architecture", "Claire Dubois", "claire@vera.test", "Rue du Rhône 20", "1204", "Genève"),
        ]
        customers = [
            Customer(organization_id=oid, **{**CUSTOMER, "name": name, "contact": contact,
                     "email": address, "address": street, "city": city, "postal_code": postal})
            for name, contact, address, street, postal, city in clients
        ]
        catalog = [
            ("Brand identity design", "1800", "project", "Logo, color palette and typography"),
            ("Website design", "150", "hr", "Responsive layouts for web and mobile"),
            ("Design consultation", "120", "hr", "Creative direction and strategy"),
            ("Print production", "350", "project", "Prepress preparation and proofing"),
            ("Photography", "680", "day", "Studio session and image editing"),
            ("Illustration", "220", "piece", "Original vector illustration"),
            ("Project management", "95", "hr", "Scheduling and production coordination"),
        ]
        products = [
            Product(organization_id=oid, name=name, price=Decimal(price), unit=unit,
                    description=description, tax=Decimal("8.1")) for name, price, unit, description in catalog
        ]
        db.session.add_all(customers + products)
        for rate in ("0", "2.6", "8.1"):
            db.session.add(TaxRate(organization_id=oid, name=f"VAT {rate}%", rate=Decimal(rate)))
        db.session.flush()

        def line(product, quantity):
            record = catalog_record(products[product])
            return {**record, "product_id": record["id"], "quantity": str(quantity)}

        for index, (age, client, state, rows) in enumerate([
            (67, 1, "paid", [(0, 1), (5, 2)]),
            (46, 3, "overdue", [(4, 2), (3, 1)]),
            (37, 4, "paid", [(1, 14), (6, 3)]),
            (22, 0, "partial", [(1, 20)]),
            (17, 2, "sent", [(4, 1), (5, 3)]),
            (9, 5, "paid", [(3, 1), (6, 2)]),
            (4, 1, "issued", [(2, 5), (1, 12)]),
            (0, 0, "draft", [(0, 1), (1, 12), (2, 3)]),
            (11, 3, "sent", [(0, 1), (1, 8)]),
        ]):
            kind = "invoice" if index < 8 else "quote"
            invoice = create_draft(kind)
            issue_date = business_today() - timedelta(days=age)
            details = default_data(kind)
            if index == 4:
                details["currency"] = "EUR"
            apply_document(invoice, {
                **details, "issue_date": issue_date.isoformat(),
                "due_date": (issue_date + timedelta(days=30)).isoformat(),
                "items": [line(i, q) for i, q in rows], "customer": catalog_record(customers[client]),
            })
            if state != "draft":
                record_issuance(invoice)
            if state in {"sent", "paid", "partial", "overdue"}:
                invoice.delivery_status = "sent"
                audit("sent", invoice=invoice, details={"detail": customers[client].email})
            if state in {"paid", "partial"}:
                invoice.paid = invoice.total if state == "paid" else Decimal("1200")
                db.session.add(Payment(organization_id=oid, invoice=invoice,
                                       amount=invoice.paid, date=issue_date + timedelta(days=7),
                                       method="Bank transfer", reference=invoice.number))
                audit("payment", invoice=invoice, details={"detail": f"{invoice.currency} {invoice.paid}"})
        db.session.commit()
    click.echo("Demo organization Forma Studio created.")
