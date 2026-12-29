"""Shared list, retry and error conventions. Existing unpaged array shapes stay intact."""
from datetime import datetime, timezone
from uuid import uuid4

from flask import abort, g, jsonify, request
from sqlalchemy import UniqueConstraint

from .extensions import db, limiter
from .models import TenantRecord
from .validation import integer, text


class Mutation(TenantRecord, db.Model):
    """An immutable retry pointer. Never duplicate PII or cache obsolete response bodies."""
    __tablename__ = "api_mutations"
    key_id = db.Column(db.ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    body_hash = db.Column(db.String(64), nullable=False)
    records = db.Column(db.JSON, nullable=False)
    __table_args__ = (UniqueConstraint("key_id", "request_hash"),)


def retry(data):
    from .integrations import _body_hash, _hash, _idempotency_hash
    from .access import scoped, org_id

    if not g.get("workspace_api_key") or "Idempotency-Key" not in request.headers:
        return None
    digest = _hash(request.method + ":" + request.path + ":" + _idempotency_hash())
    fingerprint = _body_hash(data)
    key_id = g.integration_key_id
    row = scoped(Mutation).filter_by(key_id=key_id, request_hash=digest).first()
    if row:
        if row.body_hash != fingerprint:
            abort(409, "Idempotency-Key already used with different input.")
        g.replayed = True
        return row
    return Mutation(organization_id=org_id(), key_id=key_id, request_hash=digest, body_hash=fingerprint)


def record(marker, ids):
    if marker is not None:
        marker.records = ids
        db.session.add(marker)


def search():
    return text(request.args.get("search", request.args.get("q")), "search", maximum=160)


def listing(query, model, columns):
    """Apply filters in SQL. Timestamp + id ordering gives deterministic sync pages."""
    args = request.args
    if "updated_since" in args:
        value = args["updated_since"]
        try:
            since = datetime.fromisoformat(value)
            if since.tzinfo is None or "T" not in value:
                raise ValueError
            since = since.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            raise ValueError("Use a timestamp with timezone for updated_since.") from None
        query = query.filter(columns["updated_at"] >= since)
    sort = args.get("sort", "updated_at" if "updated_since" in args else None)
    if sort is not None:
        field = columns.get(sort.removeprefix("-"))
        if field is None:
            raise ValueError("Unknown sort field.")
        desc = sort.startswith("-")
        query = query.order_by(None).order_by(field.desc() if desc else field.asc(),
                                             model.id.desc() if desc else model.id.asc())
    if "limit" in args or "offset" in args:
        limit = integer(args.get("limit", 100), "limit", 1, 100)
        offset = integer(args.get("offset", 0), "offset", 0, 1_000_000)
        total = query.order_by(None).count()
        g.page_headers = {"X-Total-Count": str(total)}
        if offset + limit < total:
            g.page_headers["X-Next-Offset"] = str(offset + limit)
        query = query.offset(offset).limit(limit)
    return query


CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
         405: "method_not_allowed", 409: "conflict", 413: "request_too_large", 415: "unsupported_media_type",
         422: "validation_error", 429: "rate_limited", 500: "internal_error", 503: "service_unavailable"}


def stamp(response):
    if g.get("page_headers"):
        response.headers.update(g.page_headers)
    if g.get("replayed"):
        response.headers["Idempotency-Replayed"] = "true"
    return response


def finish(response):
    if not request.path.startswith(("/api/v1/", "/api/workspace/v1/", "/api/sandbox/", "/api/connection")):
        return response
    stamp(response)
    trace = uuid4().hex
    response.headers["X-Request-ID"] = trace
    status = response.status_code
    if status == 429:
        import time
        limit = limiter.current_limit
        delay = max(1, int(limit.reset_at - time.time()) + 1) if limit else 60
        response.headers.setdefault("Retry-After", str(delay))
    if status >= 400:
        payload = response.get_json(silent=True) if response.is_json else None
        if not isinstance(payload, dict):
            payload = {"error": "The request could not be completed."}
        payload.setdefault("code", CODES.get(status, "request_failed"))
        payload["request_id"] = trace
        response.set_data(jsonify(payload).get_data())
        response.mimetype = "application/json"
    return response
