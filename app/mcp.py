"""Stateless MCP Streamable HTTP transport over the same five tools as local stdio."""

from urllib.parse import parse_qsl

from flask import Blueprint, abort, current_app, g, jsonify, request
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import HTTPException

from .assistant import Proposal, _payload, _prepare, _status, create_proposal
from .assistant_records import records
from .access import scoped
from .extensions import csrf, db, limiter
from .integrations import _hash, _key_owner, _record_activity, authenticate_key
from .models import utcnow
from .public_urls import is_public_origin_request, public_origin
from .static.api.joju_mcp import Server
from .validation import integer

bp = Blueprint("mcp", __name__)


def _local_call(key, path, data=None, token=None):
    """Dispatch fixed tool paths in-process. Never forward the caller's bearer token."""
    if path == "":
        return {
            "permissions": key.permissions,
            "max_amount": key.max_amount,
            "currency": key.limit_currency,
            "review_required": True,
        }
    if path.startswith("/records/"):
        name, _, params = path.removeprefix("/records/").partition("?")
        return records(key, name, MultiDict(parse_qsl(params, keep_blank_values=True)))
    if path.startswith("/requests/"):
        pk = integer(path.removeprefix("/requests/"), "id", 1)
        return _status(scoped(Proposal).filter_by(id=pk, key_id=key.id).first_or_404())
    if path == "/preview":
        action, values = _payload(data)
        return {"action": action, "preview": _prepare(key, action, values), "saved": False}
    if path == "/requests" and token:
        return create_proposal(key, _hash(token), data)[0]
    abort(404)


def _authenticate():
    if request.headers.get("Authorization", "").lower().startswith("bearer joju_"):
        try:
            return authenticate_key(scope="assistant")
        except HTTPException as error:
            if not error.response or error.response.status_code != 401:
                raise
            return None
    if current_app.config.get("MCP_REDIRECT_URI"):
        from .mcp_oauth import oauth_key

        key = oauth_key()
        if key and key.scope == "assistant":
            member = _key_owner(key)
            if member:
                g.integration_membership = member
                g.integration_scope = "assistant"
                g.integration_permissions = key.permissions or []
                g.integration_key_id = key.id
                key.last_used_at = utcnow()
                return key
    return None


@bp.post("/mcp")
@csrf.exempt
@limiter.limit("90 per minute")
def rpc():
    if request.headers.get("Origin") not in (None, public_origin()) or request.args:
        abort(403)
    if current_app.config["PRODUCTION"] and not is_public_origin_request():
        abort(403)
    key = _authenticate()
    if not key:
        auth = "Bearer"
        if current_app.config.get("MCP_REDIRECT_URI"):
            from .mcp_oauth import challenge

            auth = challenge()
        return jsonify(error="Connect an active Joju assistant."), 401, {"WWW-Authenticate": auth}
    if request.headers.get("MCP-Protocol-Version", "2025-11-25") not in (
        "2024-11-05",
        "2025-03-26",
        "2025-06-18",
        "2025-11-25",
    ):
        abort(400)
    message = request.get_json()
    server = Server(lambda *args: _local_call(key, *args))
    # Each HTTP request authenticates independently. No connection state comes from cookies.
    server.stage = 2
    try:
        reply = server.handle(message)
    except HTTPException as error:
        db.session.rollback()
        if error.code not in (400, 403, 404, 409, 422):
            raise
        reason = {
            403: "Permission denied.",
            404: "Record not found.",
            409: "State changed. Check the current record.",
        }
        reply = {
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "isError": True,
                "content": [{"type": "text", "text": reason.get(error.code, "Invalid parameters.")}],
            },
        }
        return jsonify(reply)
    if reply is None:
        db.session.rollback()
        return "", 202
    if reply.get("result", {}).get("isError") or "error" in reply:
        db.session.rollback()
    else:
        if message.get("method") == "tools/call":
            _record_activity(key, "MCP " + message["params"]["name"])
        db.session.commit()
    return jsonify(reply)
