"""Live tabs and daily public tool counts. No visitor profiles, URLs or document data."""
from collections import Counter
from datetime import datetime, timedelta
import re
from threading import Lock
from time import time

from babel import Locale
from flask import Blueprint, current_app, request
from redis import Redis
from redis.exceptions import RedisError

from .extensions import csrf, limiter
from .i18n import BUSINESS_ZONE
from .regions import visitor_country

bp = Blueprint("presence", __name__)
TTL = 90
LIMIT = 5000
KEY = "joju:active-pages:v1"
VIEW_DAYS = 30
VIEWS_KEY = "joju:public-views:v1:"
PUBLIC_AREAS = {"home": "Homepage", "free": "Invoice maker", "guides": "Guides", "docs": "API guide",
                "report": "Work report"}
SOURCE_GROUPS = {
    "gg": "Google", "se": "Other search engines", "ai": "AI assistants",
    "li": "LinkedIn", "co": "Community links", "pa": "Partner links", "sh": "Shared tools",
    "wr": "Work report to invoice", "gh": "GitHub tool links",
}
AREAS = {**PUBLIC_AREAS, "trial": "Demo", "workspace": "Workspace", "account": "Sign-in & registration"}

# Only completed operations count. In particular, /free/preview runs on every edit.
# The server chooses these keys, never the visitor or the document.
COMPLETIONS = {
    ("guest.pdf", "POST", 200, "application/pdf"): "pdf",
    ("guest.email_draft", "POST", 200, "message/rfc822"): "draft",
    ("pages.free", "POST", 200, "text/html"): "report",
    ("discovery.qr_pdf", "GET", 200, "application/pdf"): "qr",
    ("demo.start", "POST", 303, "text/html"): "demo",
    ("api_sandbox.start", "POST", 201, "application/json"): "sandbox",
}
ACTION_KEYS = ("edit", *COMPLETIONS.values(), "signup")


def _today():
    return datetime.fromtimestamp(time(), BUSINESS_ZONE).date()


def _opted_out():
    return request.headers.get("DNT") == "1" or request.headers.get("Sec-GPC") == "1"


class ActivePages:
    def __init__(self, uri):
        self.redis = Redis.from_url(uri, socket_connect_timeout=.45, socket_timeout=.45,
                                    decode_responses=True, max_connections=4) if uri.startswith(("redis://", "rediss://")) else None
        self.local = {}
        self.daily = {}
        self.lock = Lock()

    def update(self, entry=None, visible=False, counters=()):
        now = int(time())
        if counters:
            day = datetime.fromtimestamp(now, BUSINESS_ZONE).date()
        if self.redis is not None:
            with self.redis.pipeline() as pipe:
                if entry is not None:
                    pipe.zremrangebyscore(KEY, "-inf", now - TTL)
                    if visible:
                        pipe.zadd(KEY, {entry: now})
                        pipe.zremrangebyrank(KEY, 0, -LIMIT - 1)
                        pipe.expire(KEY, TTL)
                    else:
                        pipe.zrem(KEY, entry)
                if counters:
                    # Expire whole Zurich calendar days, even across DST changes.
                    key = VIEWS_KEY + day.isoformat()
                    until = datetime.combine(day + timedelta(days=VIEW_DAYS), datetime.min.time(), BUSINESS_ZONE)
                    for field in counters:
                        pipe.hincrby(key, field, 1)
                    # Distinguish a measured zero from older, page-view-only days.
                    pipe.hset(key, "usage_version", 1)
                    pipe.expireat(key, int(until.timestamp()))
                pipe.execute()
            return
        with self.lock:
            self._expire(now)
            if entry is not None:
                self.local.pop(entry, None)
                if visible:
                    if len(self.local) >= LIMIT:
                        self.local.pop(next(iter(self.local)))
                    self.local[entry] = now
            if counters:
                self._expire_daily(day)
                bucket = self.daily.setdefault(day, Counter())
                bucket.update(counters)
                bucket["usage_version"] = 1

    def _expire(self, now):
        while self.local and next(iter(self.local.values())) <= now - TTL:
            self.local.pop(next(iter(self.local)))

    def active(self):
        now = int(time())
        if self.redis is not None:
            return self.redis.zrangebyscore(KEY, now - TTL + 1, "+inf", start=0, num=LIMIT)
        with self.lock:
            self._expire(now)
            return list(self.local)

    def _expire_daily(self, today):
        for day in list(self.daily):
            if (today - day).days >= VIEW_DAYS:
                del self.daily[day]

    def view_counts(self, dates):
        if self.redis is not None:
            with self.redis.pipeline(transaction=False) as pipe:
                for day in dates:
                    pipe.hgetall(VIEWS_KEY + day.isoformat())
                return pipe.execute()
        with self.lock:
            self._expire_daily(dates[0])
            return [self.daily.get(day, {}).copy() for day in dates]


def configure(app):
    app.extensions["joju_presence"] = ActivePages(app.config["RATELIMIT_STORAGE_URI"])
    app.register_blueprint(bp)


def record_action(action):
    if action not in ACTION_KEYS or _opted_out():
        return
    try:
        current_app.extensions["joju_presence"].update(counters=("action:" + action,))
    except (RedisError, OSError):
        # A counter outage must never turn a successful export or signup into a retry.
        return


@bp.after_app_request
def count_completion(response):
    action = COMPLETIONS.get((request.endpoint, request.method, response.status_code, response.mimetype))
    if action:
        record_action(action)
    return response


@bp.post("/presence")
@csrf.exempt
@limiter.limit("120 per minute")
def signal():
    # This endpoint accepts no cookies as identity and has no read operation.
    # Only same-origin JS can send the custom header without a CORS preflight.
    if (request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            or request.headers.get("X-Joju-Page") != "1"
            or _opted_out()):
        return "", 204
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or set(data) != {"page", "area", "visible"}
            or not isinstance(data["page"], str) or not re.fullmatch("[a-f0-9]{32}", data["page"])
            or not isinstance(data["area"], str) or data["area"] not in AREAS
            or not isinstance(data["visible"], bool)):
        return "", 400
    entry = "|".join([data["area"], visitor_country() or "ZZ", data["page"]])
    counters = []
    if data["visible"] and data["area"] in PUBLIC_AREAS and request.headers.get("X-Joju-Opened") == "1":
        counters.append(data["area"])
        code = request.headers.get("X-Joju-Source")
        if code in SOURCE_GROUPS:
            counters.append("source:" + code)
    elif data["visible"] and data["area"] == "free" and request.headers.get("X-Joju-Editing") == "1":
        counters.append("action:edit")
    try:
        current_app.extensions["joju_presence"].update(entry, data["visible"], counters)
    except (RedisError, OSError):
        return "", 503
    return "", 204


def invoice_activity_today():
    """Read just today's bucket on the owner directory."""
    try:
        row, = current_app.extensions["joju_presence"].view_counts([_today()])
        return {"opens": int(row.get("free", 0)), "pdfs": int(row.get("action:pdf", 0))}
    except (RedisError, OSError, ValueError):
        return None


def _periods(values):
    return {"today": values[0], "yesterday": values[1],
            "last_seven": sum(values[:7]), "last_thirty": sum(values)}


def public_views():
    """Page loads, referrals and completed actions are separate daily counts."""
    today = _today()
    dates = [today - timedelta(days=offset) for offset in range(VIEW_DAYS)]
    try:
        rows = current_app.extensions["joju_presence"].view_counts(dates)
        totals = {name: sum(int(row.get(key, 0)) for row in rows) for key, name in PUBLIC_AREAS.items()}
        sources = {name: sum(int(row.get("source:" + code, 0)) for row in rows)
                   for code, name in SOURCE_GROUPS.items()}
        views = [sum(int(row.get(key, 0)) for key in PUBLIC_AREAS) for row in rows]
        oldest = max((i for i, row in enumerate(rows) if "usage_version" in row), default=0)
        actions = {key: _periods([int(row.get("action:" + key, 0)) for row in rows])
                   for key in ACTION_KEYS}
        opens = _periods([int(row.get("free", 0)) for row in rows])
        week = [(day.strftime("%a %d %b"), views[i], int(row.get("free", 0)),
                 int(row.get("action:pdf", 0)), int(row.get("action:signup", 0)))
                for i, (day, row) in enumerate(zip(dates[:7], rows))]
    except (RedisError, OSError, ValueError):
        return None
    return {"areas": totals, "sources": sources, "week": week, "actions": actions,
            "action_days": oldest + 1, "action_start": dates[oldest].strftime("%d %b %Y"),
            "opens": opens, **_periods(views)}


def snapshot():
    try:
        entries = current_app.extensions["joju_presence"].active()
    except (RedisError, OSError):
        return None
    countries = Counter()
    areas = Counter()
    names = Locale.parse("en").territories
    for entry in entries:
        area, country, *_ = entry.split("|") + [""]
        if area in AREAS:
            countries["Unknown" if country == "ZZ" else names.get(country, "Unknown")] += 1
            areas[AREAS[area]] += 1
    return {"total": sum(areas.values()), "countries": countries.most_common(), "areas": areas.most_common(),
            "capped": len(entries) >= LIMIT}
