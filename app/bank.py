"""CAMT review and confirmation for company members and dedicated bank keys."""

import hashlib
import json
import re

from flask import abort, current_app, g, jsonify, request, session
from itsdangerous import BadData, URLSafeTimedSerializer
from stdnum import iban

from .access import audit, membership, org_id, owned, require_module, require_write, scoped
from .api import bp
from .camt import CamtError, MAX_BYTES, parse_camt
from .extensions import csrf, db, limiter
from .i18n import request_language, translate
from .integrations import _bearer_only, bp as integrations
from .models import BankImport, BusinessProfile, Membership
from .services import as_utc


def _error(code, status=422):
    messages = {
        "account": (
            "Check the IBAN in Settings. For a QR-IBAN, add the linked statement IBAN. Use one account per file.",
            "Prüfe die IBAN in den Einstellungen. Bei einer QR-IBAN ergänze die zugehörige Kontoauszug-IBAN. Nur ein Konto pro Datei.",
            "Vérifiez l’IBAN dans les paramètres. Pour un QR-IBAN, ajoutez l’IBAN du relevé associé. Un seul compte par fichier.",
            "Verifica l’IBAN nelle impostazioni. Per un QR-IBAN aggiungi l’IBAN associato dell’estratto conto. Un solo conto per file."),
        "currency": (
            "Use a single supported account currency. Converted amounts cannot be imported.",
            "Verwende nur eine unterstützte Kontowährung. Umgerechnete Beträge können nicht importiert werden.",
            "Utilisez une seule devise de compte prise en charge. Les montants convertis ne sont pas acceptés.",
            "Usa una sola valuta supportata per il conto. Gli importi convertiti non sono ammessi."),
        "too_large": (
            "Choose a smaller XML file, up to 5 MB and 2,000 transactions.",
            "Wähle eine kleinere XML-Datei mit maximal 5 MB und 2’000 Transaktionen.",
            "Choisissez un fichier XML plus petit, de 5 Mo et 2 000 opérations au maximum.",
            "Seleziona un file XML più piccolo, fino a 5 MB e 2’000 transazioni."),
        "invalid": (
            "Choose a valid CAMT.053 or CAMT.054 XML file from your bank.",
            "Wähle eine gültige CAMT.053- oder CAMT.054-XML-Datei deiner Bank.",
            "Choisissez un fichier XML CAMT.053 ou CAMT.054 valide de votre banque.",
            "Scegli un file XML CAMT.053 o CAMT.054 valido della tua banca."),
        "entry": (
            "Check booking dates, amounts and batch totals. Export a detailed statement from your bank.",
            "Prüfe Buchungsdaten, Beträge und Sammelbuchungen. Exportiere einen detaillierten Kontoauszug.",
            "Vérifiez les dates, les montants et les totaux des lots. Exportez un relevé détaillé.",
            "Controlla date, importi e totali dei lotti. Esporta un estratto conto dettagliato."),
        "choice": (
            "Choose an open invoice in the payment currency or skip the transaction.",
            "Wähle eine offene Rechnung in der Zahlungswährung oder überspringe die Buchung.",
            "Sélectionnez une facture ouverte de même devise ou ignorez l’opération.",
            "Scegli una fattura aperta nella valuta del pagamento o ignora il movimento."),
        "stale": (
            "The preview expired or changed. Review the file again before confirming.",
            "Die Vorschau ist abgelaufen oder hat sich geändert. Prüfe die Datei erneut.",
            "L’aperçu a expiré ou a changé. Vérifiez à nouveau le fichier.",
            "L’anteprima è scaduta o è cambiata. Controlla di nuovo il file."),
        "empty": (
            "Select at least one payment to confirm.", "Wähle mindestens eine Zahlung aus.",
            "Sélectionnez au moins un paiement.", "Seleziona almeno un pagamento."),
    }
    abort(status, translate(request.headers.get("X-UI-Language") or request_language(), *messages[code]))


def settlement_account(primary, alternate):
    if not alternate or not re.fullmatch(r"(CH|LI)\d{2}3[01]\d{3}[A-Z0-9]{12}", iban.compact(primary)):
        return ""
    value = iban.compact(alternate) if isinstance(alternate, str) else ""
    if (not iban.is_valid(primary) or not iban.is_valid(value) or value[:2] not in {"CH", "LI"}
            or 30000 <= int(value[4:9]) <= 31999):
        _error("account")
    return value


def _authorize(*, lock=False):
    member = membership()
    if "integration_key_id" not in g and session.get("demo_token"):
        abort(403)
    if lock and "integration_key_id" not in g:
        # Bearer requests already hold the key lock, which also guards key
        # revocation on demotion. Do not invert the membership/key lock order.
        # Recheck live grants under a lock even when a preview came from another tab.
        query = Membership.query.filter_by(user_id=member.user_id, organization_id=org_id())
        if db.engine.dialect.name == "sqlite":
            query.update({"role": Membership.role}, synchronize_session=False)
        query.populate_existing().with_for_update().one_or_404()
    require_write()
    require_module("payments")
    require_module("invoices")


def _choices(raw, count):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            _error("choice")
        return dict(pairs)
    try:
        choices = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        _error("choice")
    if not isinstance(choices, dict) or len(choices) > count:
        _error("choice")
    for key, value in choices.items():
        if not re.fullmatch(r"0|[1-9][0-9]{0,3}", key) or int(key) >= count:
            _error("choice")
        if not isinstance(value, bool) and not (type(value) is int and 0 < value <= 2147483647):
            _error("choice")
    return {int(k): v for k, v in choices.items()}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _history(item, detail=False):
    result = {k: getattr(item, k) for k in (
        "id", "kind", "account", "currency", "count", "applied_count", "skipped")}
    result["created_at"] = as_utc(item.created_at)
    if detail:
        result["rows"] = item.rows
    return result


def _review(confirm):
    from .reconciliation import Review

    _authorize()
    if (list(request.files) != ["file"] or len(request.files.getlist("file")) != 1
            or set(request.form) - {"token", "choices", "csrf_token"}
            or any(len(request.form.getlist(k)) > 1 for k in request.form)):
        _error("invalid")
    uploaded = request.files["file"]
    if not (uploaded.filename or "").lower().endswith(".xml"):
        _error("invalid")
    data = uploaded.stream.read(MAX_BYTES + 1)
    try:
        statement = parse_camt(data)
    except CamtError as exc:
        if exc.code in ("account", "currency", "too_large"):
            _error(exc.code, 413 if exc.code == "too_large" else 422)
        _error("entry" if exc.code in ("amount", "batch", "date", "invalid_entry") else "invalid")
    choices = _choices(request.form.get("choices", "{}"), len(statement.transactions))
    oid = org_id()
    binding = _digest([oid, membership().user_id, g.get("integration_key_id"),
                       hashlib.sha256(data).hexdigest(), choices])
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="joju.bank.v1",
                                    signer_kwargs={"digest_method": hashlib.sha256})
    profile = scoped(BusinessProfile)
    if confirm:
        token = request.form.get("token", "")
        if len(token) > 512:
            _error("stale", 409)
        try:
            signed = signer.loads(token, max_age=900)
        except BadData:
            _error("stale", 409)
        if signed["request"] != binding:
            _error("stale", 409)
        _authorize(lock=True)
        profile = profile.with_for_update()
    details = profile.one().details
    if confirm:
        previous = scoped(BankImport).filter_by(confirmation=_digest(token)).first()
        if previous:
            return jsonify(_history(previous, True))
    primary = iban.compact(details.get("iban") or "")
    accounts = {primary, details.get("statement_iban")} - {None, ""}
    if (not iban.is_valid(primary) or statement.iban not in accounts
            or any(t.creditor_iban and t.creditor_iban not in accounts for t in statement.transactions)):
        _error("account")
    try:
        review = Review(statement, choices, accounts)
    except ValueError:
        _error("choice")
    preview = review.preview()
    proof = {"request": binding, "review": _digest([sorted(accounts), primary, preview["rows"], review.versions])}
    if not confirm:
        return jsonify(**preview, token=signer.dumps(proof))
    if proof != signed:
        _error("stale", 409)
    if not review.selected:
        _error("empty")
    item = BankImport(
        organization_id=oid, actor_id=membership().user_id, confirmation=_digest(token),
        kind=statement.kind, account=preview["account"], currency=statement.currency,
        skipped=statement.skipped, count=len(review.rows), applied_count=len(review.selected),
        rows=review.history_rows(),
    )
    db.session.add(item)
    review.post(item)
    audit("bank_import", details={"import_id": item.id, "payments": item.applied_count})
    db.session.flush()
    result = _history(item, True)
    if "integration_key_id" not in g:
        db.session.commit()
    return jsonify(result), 201


@bp.post("/bank-imports/preview")
@limiter.limit("60 per minute")
def bank_preview():
    return _review(False)


@bp.post("/bank-imports/confirm")
@limiter.limit("15 per minute")
def bank_confirm():
    return _review(True)


@bp.get("/bank-imports")
def bank_history():
    _authorize()
    query = scoped(BankImport)
    if "before" in request.args:
        before = request.args.get("before", type=int)
        if before is None or not 1 <= before <= 2147483647:
            abort(400)
        query = query.filter(BankImport.id < before)
    return jsonify([_history(row) for row in query.order_by(BankImport.id.desc()).limit(50)])


@bp.get("/bank-imports/<int:import_id>")
def bank_detail(import_id):
    _authorize()
    return jsonify(_history(owned(BankImport, import_id), True))


@integrations.post("/api/v1/bank-imports/preview")
@csrf.exempt
@limiter.limit("60 per minute")
@_bearer_only(bank=True)
def api_bank_preview(key):
    return _review(False)


@integrations.post("/api/v1/bank-imports/confirm")
@csrf.exempt
@limiter.limit("15 per minute")
@_bearer_only(bank=True)
def api_bank_confirm(key):
    return _review(True)


@integrations.get("/api/v1/bank-imports")
@limiter.limit("120 per minute")
@_bearer_only(bank=True)
def api_bank_history(key):
    return bank_history()


@integrations.get("/api/v1/bank-imports/<int:import_id>")
@limiter.limit("120 per minute")
@_bearer_only(bank=True)
def api_bank_detail(key, import_id):
    return bank_detail(import_id)
