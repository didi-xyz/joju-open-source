"""Only for isolated test databases. No provider connections or real owner credentials."""
import pyotp
from werkzeug.security import generate_password_hash

from app.admin import _cipher, _owner_digest
from app.extensions import db
from app.models import AdminOwner


ADMIN_PASSWORD = "test-only owner phrase 0309!"
ADMIN_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


def install_admin(app):
    assert app.testing and app.config["ADMIN_EMAIL"].endswith(".test")
    with app.app_context():
        assert not AdminOwner.query.first()
        owner = AdminOwner(id=1, owner_digest=_owner_digest(),
            password_hash=generate_password_hash(ADMIN_PASSWORD),
            last_step=-1, recovery_digests=[])
        owner.encrypted_totp = _cipher(owner, ADMIN_PASSWORD).encrypt(ADMIN_SECRET.encode()).decode()
        db.session.add(owner)
        db.session.commit()


def login_admin(app):
    install_admin(app)
    browser = app.test_client()
    response = browser.post("/admin/login", data={
        "email": app.config["ADMIN_EMAIL"], "password": ADMIN_PASSWORD,
        "code": pyotp.TOTP(ADMIN_SECRET).now(),
    })
    assert response.status_code == 303
    return browser
