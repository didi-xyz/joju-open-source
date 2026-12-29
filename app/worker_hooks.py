"""Gunicorn scheduler for opt-in invoices and reminders with PostgreSQL leader election."""

import os
from threading import Thread
from time import sleep


def run_once(app):
    from .assistant import LIFETIME, Proposal
    from .automations import run_due
    from .delivery import run_followups
    from .extensions import db
    from .mcp_oauth import purge_expired
    from .models import EmailChallenge, utcnow
    from .trust import purge_contacts
    from .webhook_dispatch import purge

    with app.app_context():
        # The lock expires automatically on transaction loss, including a worker restart.
        # Each company commits independently in run_due. Per-schedule locks and stable
        # monthly IDs also protect against overlap with a CLI run or manual preparation.
        with db.engine.begin() as guard:
            if not guard.scalar(db.text("SELECT pg_try_advisory_xact_lock(1798834549, 103)")):
                return
            Proposal.query.filter(
                Proposal.state == "pending", Proposal.created_at <= utcnow() - LIFETIME
            ).update({Proposal.payload: None, Proposal.state: "expired"}, synchronize_session=False)
            purge_expired()
            purge_contacts()
            EmailChallenge.query.filter(EmailChallenge.expires_at <= utcnow()).delete(synchronize_session=False)
            purge()
            db.session.commit()
            count, failures = run_due()
            if count or failures:
                app.logger.info("Recurring invoices created=%d failed_companies=%d", count, failures)
            accepted = run_followups()
            if accepted:
                app.logger.info("Scheduled reminder submissions accepted=%d", accepted)


def _loop(app):
    sleep(30)
    while True:
        try:
            run_once(app)
        except Exception:
            app.logger.error("Scheduled draft check failed. Will retry.")
        sleep(900)


def _webhook_loop(app):
    from .webhook_dispatch import dispatch

    # Independent of the 15-minute reminder job. Workers claim disjoint rows
    # and recover expired leases when a process restarts during delivery.
    while True:
        try:
            with app.app_context():
                processed = dispatch()
        except Exception:
            processed = 0
            # Even exception text can contain a sensitive destination.
            app.logger.error("Webhook dispatch interrupted. Will retry.")
        sleep(1 if processed else 15)


def post_worker_init(worker):
    app = worker.wsgi
    if (
        app.config.get("PRODUCTION")
        and app.config["SQLALCHEMY_DATABASE_URI"].startswith("postgresql")
        and os.getenv("JOJU_SCHEDULER", "1") != "0"
    ):
        Thread(target=_loop, args=(app,), daemon=True, name="joju-draft-check").start()
        Thread(target=_webhook_loop, args=(app,), daemon=True, name="joju-webhooks").start()
