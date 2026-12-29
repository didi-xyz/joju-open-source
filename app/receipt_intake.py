"""Receipt-only machine uploads. Integration keys never read the existing receipt."""
from flask import Blueprint, abort, jsonify, render_template, request

from .access import require_write
from .extensions import csrf, limiter
from .integrations import _bearer_only, authenticate_key
from .receipts import store_evidence

bp = Blueprint("receipt_intake", __name__)


@bp.get("/receipt-inbox")
def guide():
    return render_template("receipt_inbox.html")


@bp.post("/api/v1/receipts")
@csrf.exempt
@limiter.limit("30 per minute")
@_bearer_only(scope="receipt_upload")
def upload(key):
    if (request.mimetype != "multipart/form-data" or request.args or request.form
            or set(request.files) != {"file"} or len(request.files.getlist("file")) != 1):
        raise ValueError("Upload one receipt in the multipart file field.")
    organization_id, uploader_id, key_id = key.organization_id, key.created_by, key.id

    def recheck():
        # Recognition runs without a database lock. Discard the result if the
        # original key was rotated, expired, paused or revoked in the meantime.
        current = authenticate_key(scope="receipt_upload")
        if (current.organization_id, current.created_by, current.id) != (organization_id, uploader_id, key_id):
            abort(403)
        require_write(owner=True)

    # Unattended forwarding never sends attachments to external AI providers.
    _, duplicate, _ = store_evidence(request.files["file"], uid=uploader_id, lock_writer=recheck, use_ai=False)
    if duplicate:
        return jsonify(duplicate=True)
    return jsonify(duplicate=False, review_required=True), 201
