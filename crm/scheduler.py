"""Runs the recurring jobs every few minutes in a background thread.

Only one process runs the scheduler at a time (a lock file next to the
database guarantees it), so it is safe with several web workers. You can
turn it off with SCHEDULER_ENABLED=0 and call `flask --app crm run-jobs`
from cron instead.
"""
import os
import threading
import time

_lock_handle = None


def _acquire_lock(path):
    global _lock_handle
    try:
        import fcntl
    except ImportError:  # Windows: no cross-process lock; assume a single process
        return True
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    _lock_handle = handle  # keep it open for the life of the process
    return True


def start(app):
    # With `flask run --debug`, only start in the reloaded child process.
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    if not _acquire_lock(app.config["DATABASE"] + ".scheduler.lock"):
        return
    interval = max(60, app.config["SCHEDULER_INTERVAL_SECONDS"])

    def loop():
        from .jobs import run_all_jobs

        time.sleep(10)  # let the app finish starting
        while True:
            with app.app_context():
                try:
                    run_all_jobs()
                except Exception:
                    app.logger.exception("Scheduler run failed")
            time.sleep(interval)

    threading.Thread(target=loop, name="crm-scheduler", daemon=True).start()
    app.logger.info("Scheduler started (every %ss)", interval)
