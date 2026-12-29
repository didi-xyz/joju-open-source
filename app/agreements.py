"""Versioned notice and acceptance for people, never for API keys or demo data."""
from datetime import datetime

from flask import current_app, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from .extensions import db
from .i18n import request_language, translate
from .models import utcnow

# Bump only for material changes. Keep a copy of each reviewed edition in Git.
TERMS = "2026-12-29"
DPA = "2026-12-29.2"
PRIVACY = "2026-12-29.2"


class Acceptance(db.Model):
    __tablename__ = "legal_acceptances"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    terms_version = db.Column(db.String(32), nullable=False)
    dpa_version = db.Column(db.String(32))
    accepted_at = db.Column(db.DateTime(timezone=True), nullable=False)


def edition(business=True):
    return TERMS + ("+" + DPA if business else "")


def approved():
    return current_app.config.get("LEGAL_REVIEWED_VERSION") == edition()


def acceptance_error():
    return translate(request_language(), "Please accept the current terms to continue.",
                     "Bitte akzeptiere die aktuellen Bedingungen, um fortzufahren.",
                     "Veuillez accepter les conditions en vigueur pour continuer.",
                     "Per continuare, accetta le condizioni in vigore.")


def proof(data, business=True):
    if data.get("accept_terms") != edition(business):
        raise ValueError(acceptance_error())
    # Server time of the affirmative action, including when email verification follows later.
    return {"edition": edition(business), "at": utcnow().isoformat()}


def valid(proof_data, business=True):
    return bool(proof_data and proof_data.get("edition") == edition(business))


def record(user, proof_data, business=True):
    if not valid(proof_data, business):
        raise ValueError(acceptance_error())
    db.session.add(Acceptance(user_id=user.id, terms_version=TERMS, dpa_version=DPA if business else None,
                              accepted_at=datetime.fromisoformat(proof_data["at"])))


def is_founder():
    from .portability import founding_memberships
    return founding_memberships(current_user.id).first() is not None


def current_agreement():
    last = Acceptance.query.filter_by(user_id=current_user.id).order_by(Acceptance.id.desc()).first()
    # Existing users should not be prompted to accept a draft before release.
    if not last:
        return not approved()
    return last.terms_version == TERMS and (last.dpa_version == DPA or not is_founder())


def require_current():
    """Request review in human workspaces. Keep account exit, export and legal pages reachable."""
    if (not session.get("_user_id") or session.get("demo_token") or session.get("account_only")
            or request.endpoint in {None, "pages.free", "integrations.docs", "receipt_intake.guide",
                                    "automations.recipes", "static", "health"}
            or (request.path not in {"/settings/developers", "/api/oauth/authorize", "/oauth/authorize"}
                and request.blueprint not in {"credit_notes", "pages", "api", "reports", "documents", "payroll", "projects",
                                         "expenses", "receipts", "mailbox", "integrations", "automations",
                                         "invitations", "webhooks", "chat", "assistant"})
            or not current_user.is_authenticated):
        return
    from .auth import reserved_address
    if reserved_address(current_user.email) or session.get("legal_edition") == edition():
        return
    if current_agreement():
        return
    review_url = url_for("auth.review_terms", lang=request_language())
    if request.method in {"GET", "HEAD"} and not request.path.startswith("/api/"):
        return redirect(review_url, 303)
    return jsonify(error=acceptance_error(), code="terms_required", review_url=review_url), 403


@login_required
def review_terms():
    if session.get("demo_token") or current_agreement():
        return redirect("/", 303)
    business = is_founder()
    error = None
    if request.method == "POST":
        try:
            decision = proof(request.form, business)
        except ValueError as exc:
            error = str(exc)
        else:
            record(current_user, decision, business)
            db.session.commit()
            session["legal_edition"] = edition()
            return redirect("/", 303)
    return render_template("review_terms.html", business=business, error=error), 422 if error else 200
