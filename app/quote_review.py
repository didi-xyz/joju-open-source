"""Private quote review. A link proves possession, never the signer's identity."""

import hashlib
import json
import re
import secrets
from datetime import timedelta
from functools import partial
from io import BytesIO

from flask import Blueprint, abort, current_app, g, jsonify, request, send_file
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.utils import secure_filename

from .access import audit, owned, require_module, scoped
from .extensions import db, limiter
from .i18n import (
    business_today,
    format_date,
    format_decimal,
    request_language,
    translate,
)
from .models import AuditEvent, Invoice, PublicLink, TenantRecord, utc_timestamp, utcnow
from .rendering import _template, render_invoice_pdf
from .services import as_utc, conversion_key, invoice_attachments, item_dict
from .validation import email, text

public = Blueprint("public", __name__)


class QuoteReview(TenantRecord, db.Model):
    """One immutable original across deliveries, link rotation and renderer upgrades."""
    __tablename__ = "quote_reviews"
    invoice_id = db.Column(db.ForeignKey("invoices.id"), nullable=False, unique=True)
    pdf = db.deferred(db.Column(db.LargeBinary, nullable=False))
    sha256 = db.Column(db.String(64), nullable=False)
    binding = db.Column(db.String(64), nullable=False)


class QuoteSignature(TenantRecord, db.Model):
    __tablename__ = "quote_signatures"
    review_id = db.Column(db.ForeignKey("quote_reviews.id"), nullable=False, unique=True)
    link_id = db.Column(db.ForeignKey("public_links.id"), nullable=False)
    name = db.Column(db.String(160), nullable=False)
    email = db.Column(db.String(254), nullable=False)
    consent = db.Column(db.Text, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)


def _binding(doc):
    # Ignore operational updates (a link view changes the ORM version).
    data = [
        doc.organization_id, doc.id, doc.number, doc.business, doc.customer, doc.branding,
        doc.issue_date, doc.due_date, doc.currency, doc.total, doc.discount, doc.shipping,
        {k: v for k, v in doc.options.items() if k != "quote_decision"},
        [item_dict(item) for item in doc.items],
        [a.id for a in invoice_attachments(doc) if a.append_to_pdf],
    ]
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def _hash(token, quote):
    # Existing PDF-only links can never be exchanged for signing rights.
    return hashlib.sha256((("quote:" if quote else "") + token).encode()).hexdigest()


def check_email_share(invoice):
    """Check an existing signing snapshot without publishing anything."""
    if invoice.state != "issued" or invoice.filing == "trash" or g.get("public_demo"):
        abort(409, "Only issued documents can be shared.")
    if invoice.kind == "quote":
        row = QuoteReview.query.filter_by(organization_id=invoice.organization_id, invoice_id=invoice.id).one_or_none()
        if row and row.binding != _binding(invoice):
            abort(409, "The shared quote has changed. Issue a correction.")
        return row


def email_share_url(invoice, *, pdf=None):
    """Caller authorizes, locks the document and commits with the delivery record."""
    row = check_email_share(invoice)
    oid = invoice.organization_id
    quote = invoice.kind == "quote"
    if quote and not row:
        if pdf is None:
            pdf = render_invoice_pdf(invoice)
        db.session.add(QuoteReview(
            organization_id=oid, invoice_id=invoice.id, pdf=pdf,
            sha256=hashlib.sha256(pdf).hexdigest(), binding=_binding(invoice),
        ))
    token = secrets.token_urlsafe(32)
    db.session.add(PublicLink(
        organization_id=oid, invoice_id=invoice.id, token_hash=_hash(token, quote),
        expires_at=utcnow() + timedelta(days=30),
    ))
    base = current_app.config["PUBLIC_URL"] or request.url_root.rstrip("/")
    return base + ("/shared/quote#" if quote else "/shared/") + token


def _resolve(token, *, quote=False, lock=False):
    if not re.fullmatch(r"[\w-]{43}", token, re.ASCII):
        abort(404)
    active = PublicLink.query.filter_by(token_hash=_hash(token, quote), revoked=False)
    selector = active.with_entities(PublicLink.organization_id, PublicLink.invoice_id).first_or_404()
    documents = Invoice.query.filter_by(
        organization_id=selector.organization_id, id=selector.invoice_id, state="issued",
    ).filter(Invoice.filing != "trash")
    if quote:
        documents = documents.filter_by(kind="quote")
    # Acquire locks in the same order as revoke, cancel, file and convert.
    if lock:
        if db.engine.dialect.name == "sqlite":
            documents.update({Invoice.updated_at: Invoice.updated_at}, synchronize_session=False)
        documents = documents.with_for_update()
    doc = documents.populate_existing().first_or_404()
    link = active.filter_by(organization_id=doc.organization_id, invoice_id=doc.id).filter(
        PublicLink.expires_at > utcnow()
    ).first_or_404()
    return link, doc


def _record_view(doc):
    # Coalesce quick refreshes. No IP, user agent, cookies or tracking pixels.
    if request.method == "HEAD" or "prefetch" in (
        request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")
    ).lower():
        return
    if doc.delivery_status == "viewed" and AuditEvent.query.filter_by(
        organization_id=doc.organization_id, invoice_id=doc.id, action="viewed",
    ).filter(AuditEvent.created_at >= utcnow() - timedelta(minutes=1)).first():
        return
    doc.delivery_status = "viewed"
    audit("viewed", invoice=doc, organization_id=doc.organization_id, public=True)
    db.session.commit()


@public.get("/shared/<token>")
@limiter.limit("30 per minute")
def shared_pdf(token):
    # Includes legacy quote links. Keep them strictly read-only.
    _, doc = _resolve(token)
    g.public_logo_org = doc.organization_id
    content = render_invoice_pdf(doc)
    _, doc = _resolve(token, lock=True)
    result = _pdf(content, doc.number)
    _record_view(doc)
    return result


def _pdf(content, number, *, download=False):
    return send_file(BytesIO(content), mimetype="application/pdf", conditional=False,
                     as_attachment=download, download_name=(secure_filename(number) or "quote") + ".pdf")


def _review(doc):
    return QuoteReview.query.filter_by(organization_id=doc.organization_id, invoice_id=doc.id).first_or_404()


def _original(review):
    if hashlib.sha256(review.pdf).hexdigest() != review.sha256:
        abort(409)
    return review.pdf


def _eligible(doc):
    return (
        doc.filing == "active" and doc.due_date >= business_today()
        and not doc.options.get("quote_decision")
        and not Invoice.query.filter_by(
            organization_id=doc.organization_id, kind="invoice", client_id=conversion_key(doc.id),
        ).first()
    )


def _consent(tr):
    return tr(
        "I am authorised to accept this quote and its terms. I sign by typing my name.",
        "Ich bin berechtigt, dieses Angebot mitsamt den Bedingungen anzunehmen. Mit meinem Namen unterschreibe ich.",
        "Je suis habilité à accepter ce devis et ses conditions. Je signe en saisissant mon nom.",
        "Ho facoltà di accettare questo preventivo e le sue condizioni. Firmo digitando il mio nome.",
    )


def _context(doc):
    lang = doc.options["language"]
    tr = partial(translate, lang)
    return {
        "lang": lang, "tr": tr, "doc": doc, "total": format_decimal(doc.total, doc.currency, lang),
        "due": format_date(doc.due_date, doc.options.get("date_format")), "consent": _consent(tr),
    }


@public.get("/shared/quote")
@limiter.limit("60 per minute")
def quote_shell():
    # Only a static shell is fetched by automatic email scanners. The fragment is
    # sent in a same-origin CSRF-protected POST, never in a URL or a Referer.
    lang = request_language()
    return _template("review/shell.html", lang=lang, tr=partial(translate, lang))


@public.post("/shared/quote")
@limiter.limit("30 per minute")
def review_quote():
    _, doc = _resolve(request.form.get("token", ""), quote=True, lock=True)
    review = _review(doc)
    if review.binding != _binding(doc):
        abort(409)
    markup = _template(
        "review/quote.html", **_context(doc), eligible=_eligible(doc), expired=doc.due_date < business_today(),
        digest=review.sha256,
    )
    _record_view(doc)
    return markup


def _receipt_key():
    return URLSafeTimedSerializer(current_app.secret_key, salt="joju-quote-acceptance-v1")


@public.post("/shared/quote/sign")
@limiter.limit("8 per minute")
def sign_quote():
    link, doc = _resolve(request.form.get("token", ""), quote=True, lock=True)
    review = _review(doc)
    if (not _eligible(doc) or review.binding != _binding(doc)
            or request.form.get("digest") != review.sha256):
        abort(409)
    _original(review)
    context = _context(doc)
    tr = context["tr"]
    try:
        name = text(request.form.get("name"), "name", required=True)
        if (request.form.get("agree") != "yes" or not any(c.isalpha() for c in name)
                or not name.isprintable()):
            raise ValueError()
        address = email(request.form.get("email"))
    except ValueError:
        return jsonify(error=tr(
            "Enter your full name, email and consent.", "Bitte Namen, E-Mail und Zustimmung angeben.",
            "Indiquez votre nom, votre e-mail et votre accord.", "Inserisci nome, e-mail e consenso.",
        )), 422
    expected = doc.customer.get("email")
    if expected and address.casefold() != expected.casefold():
        return jsonify(error=tr(
            "Use the customer email on this quote.", "Verwende die E-Mail-Adresse des Kunden auf diesem Angebot.",
            "Utilisez l’e-mail du client indiqué sur le devis.", "Usa l’e-mail del cliente riportata sul preventivo.",
        )), 422
    signature = QuoteSignature(
        organization_id=doc.organization_id, review_id=review.id, link_id=link.id,
        name=name, email=address, consent=context["consent"], sha256=review.sha256,
    )
    db.session.add(signature)
    doc.options = {**doc.options, "quote_decision": "accepted"}
    doc.delivery_status = "viewed"
    audit("quote_signed", invoice=doc, organization_id=doc.organization_id, public=True,
          details={"sha256": review.sha256})
    db.session.flush()
    # A forwarded link reveals only that the quote was accepted. The person who
    # just signed can save a copy containing their private details for one hour.
    receipt = _receipt_key().dumps([link.id, signature.id])
    markup = _template("review/signed.html", **context, receipt=receipt)
    db.session.commit()
    return markup


@public.post("/shared/quote/pdf")
@limiter.limit("20 per minute")
def quote_pdf():
    link, doc = _resolve(request.form.get("token", ""), quote=True)
    review = _review(doc)
    if "receipt" in request.form:
        signature = QuoteSignature.query.filter_by(
            organization_id=doc.organization_id, review_id=review.id, link_id=link.id,
        ).first_or_404()
        try:
            key = _receipt_key().loads(request.form["receipt"], max_age=3600)
        except BadData:
            abort(404)
        if key != [link.id, signature.id]:
            abort(404)
        return _accepted_copy(doc, review, signature)
    return _pdf(_original(review), doc.number)


def signed_decision(doc):
    return scoped(QuoteSignature).join(QuoteReview).filter(
        QuoteReview.organization_id == doc.organization_id, QuoteReview.invoice_id == doc.id,
    ).one_or_none()


def signature_details(doc):
    if doc.options.get("quote_decision") == "accepted":
        signature = signed_decision(doc)
        if signature:
            return {
                "name": signature.name, "email": signature.email, "signed_at": as_utc(signature.created_at),
                "sha256": signature.sha256,
            }


def accepted_download(invoice_id):
    require_module("quotes")
    doc = scoped(Invoice).filter_by(id=invoice_id, kind="quote").first_or_404()
    signature = signed_decision(doc)
    if not signature:
        abort(404)
    review = owned(QuoteReview, signature.review_id)
    if request.args.get("original") == "1":
        return _pdf(_original(review), doc.number, download=True)
    return _accepted_copy(doc, review, signature)


def _accepted_copy(doc, review, signature):
    from pypdf import PdfWriter
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    from .rendering import print_fonts

    if review.sha256 != signature.sha256 or review.binding != _binding(doc):
        abort(409)
    original = _original(review)
    markup = _template(
        "review/receipt.html", **_context(doc), fonts=print_fonts(), signer=signature,
        timestamp=utc_timestamp(signature.created_at).strftime("%Y-%m-%d %H:%M:%S UTC"),
    )
    fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False, fail_on_errors=True)
    proof = HTML(string=markup, url_fetcher=fetcher).write_pdf()
    copy = PdfWriter(clone_from=BytesIO(original))
    copy.append(BytesIO(proof))
    output = BytesIO()
    copy.write(output)
    return _pdf(output.getvalue(), doc.number + "-accepted", download=True)
