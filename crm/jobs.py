"""Background work: one-off tasks (searches, email lookups) and the recurring
jobs (send due emails, check the inbox) that the scheduler runs."""
from concurrent.futures import ThreadPoolExecutor

import click
from flask import current_app

from .db import execute, now_iso, query

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="crm-job")


def submit(fn, *args, **kwargs):
    """Run fn(*args) in the background with an app context."""
    app = current_app._get_current_object()

    def wrapper():
        with app.app_context():
            try:
                fn(*args, **kwargs)
            except Exception:
                app.logger.exception("Background job %s failed", getattr(fn, "__name__", fn))

    if app.config.get("RUN_JOBS_INLINE"):
        wrapper()
    else:
        _executor.submit(wrapper)


def _record(job, fn):
    run_id = execute("INSERT INTO job_runs (job, status, started_at) VALUES (?, 'running', ?)", (job, now_iso()))
    try:
        result = fn() or {}
        status, detail = result.get("status", "ok"), result.get("detail", "")
    except Exception as exc:
        current_app.logger.exception("Job %s failed", job)
        status, detail = "error", str(exc)[:500]
    execute("UPDATE job_runs SET status = ?, detail = ?, finished_at = ? WHERE id = ?", (status, detail, now_iso(), run_id))
    # Keep the log small.
    execute("DELETE FROM job_runs WHERE id NOT IN (SELECT id FROM job_runs ORDER BY id DESC LIMIT 500)")
    return status, detail


def run_all_jobs():
    """Check the inbox first (so replies stop follow-ups), then send due emails."""
    from .inbox import poll_inbox
    from .outreach import process_due

    results = {}
    results["check_inbox"] = _record("check_inbox", poll_inbox)
    results["send_emails"] = _record("send_emails", process_due)
    return results


def last_runs():
    return {
        job: query("SELECT * FROM job_runs WHERE job = ? ORDER BY id DESC LIMIT 1", (job,), one=True)
        for job in ("check_inbox", "send_emails")
    }


def register_cli(app):
    @app.cli.command("run-jobs")
    def run_jobs_command():
        """Check the inbox and send due emails once (use with cron if you prefer)."""
        for job, (status, detail) in run_all_jobs().items():
            click.echo(f"{job}: {status} — {detail}")

    @app.cli.command("rescore-tiers")
    def rescore_tiers_command():
        """Re-score high-end / tight-budget labels after editing crm/venue_tiers.py."""
        from .enrich import rescore_tiers
        from .sourcing import _add_high_end

        changed = rescore_tiers()
        # High-end-only tour stops pick up venues that now qualify.
        for search in query("SELECT id FROM searches WHERE high_end = 1 AND stop_id IS NOT NULL"):
            _add_high_end(search["id"])
        click.echo(", ".join(f"{table}: {n} re-labelled" for table, n in changed.items()))

    @app.cli.command("create-admin")
    @click.option("--email", prompt=True)
    @click.option("--name", prompt=True)
    @click.password_option()
    def create_admin_command(email, name, password):
        """Create an admin account from the command line."""
        from .auth import create_user

        create_user(email, name, password, role="admin")
        click.echo(f"Created admin {email}")
