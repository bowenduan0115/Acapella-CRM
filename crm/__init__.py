"""A cappella booking CRM — application factory."""
import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from flask import Flask, g, render_template

from . import constants, csrf, db
from .activity import ICONS


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object("crm.config.Config")
    if test_config:
        app.config.update(test_config)

    if app.config["SECRET_KEY"] == "dev-only-change-me" and not app.config.get("TESTING"):
        app.logger.warning("SECRET_KEY is not set. Set a random SECRET_KEY in .env before inviting your group.")

    db.init_app(app)
    csrf.init_app(app)
    _register_template_helpers(app)

    from .routes import auth, calls, campaigns, dashboard, gigs, leads, outbox, public, settings, sourcing, tours

    for module in (auth, dashboard, leads, calls, tours, gigs, sourcing, campaigns, outbox, settings, public):
        app.register_blueprint(module.bp)

    from . import jobs

    jobs.register_cli(app)

    @app.errorhandler(403)
    def forbidden(_e):
        return render_template("error.html", code=403, message="Only admins can do that."), 403

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("error.html", code=404, message="That page doesn't exist."), 404

    @app.errorhandler(400)
    def bad_request(e):
        return render_template("error.html", code=400, message=e.description), 400

    if app.config["SCHEDULER_ENABLED"] and not app.config.get("TESTING"):
        from . import scheduler

        scheduler.start(app)

    return app


def _group_tz():
    if "group_tz" not in g:
        from .settings_store import get_setting

        try:
            g.group_tz = ZoneInfo(get_setting("timezone") or "America/New_York")
        except Exception:
            g.group_tz = ZoneInfo("America/New_York")
    return g.group_tz


def _parse(value):
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _register_template_helpers(app):
    @app.template_filter("localtime")
    def localtime(value, fmt=None):
        dt = _parse(value)
        if not dt:
            return ""
        dt = dt.astimezone(_group_tz())
        if fmt:
            return dt.strftime(fmt)
        # Built by hand so it works on Windows too (no %-d there).
        hour = dt.hour % 12 or 12
        return f"{dt:%b} {dt.day}, {dt.year} {hour}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'}"

    @app.template_filter("localdate")
    def localdate(value):
        dt = _parse(value)
        if not dt:
            return value or ""
        dt = dt.astimezone(_group_tz()) if isinstance(value, datetime) or "T" in str(value) else dt
        return f"{dt:%b} {dt.day}, {dt.year}"

    @app.template_filter("reltime")
    def reltime(value):
        dt = _parse(value)
        if not dt:
            return ""
        seconds = (datetime.now(timezone.utc) - dt).total_seconds()
        future = seconds < 0
        seconds = abs(seconds)
        for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
            if seconds >= size:
                n = int(seconds // size)
                text = f"{n} {unit}{'s' if n != 1 else ''}"
                return f"in {text}" if future else f"{text} ago"
        return "just now"

    @app.template_filter("safe_url")
    def safe_url(value):
        """Only allow http(s) links from map data / user input (blocks javascript: URLs)."""
        value = (value or "").strip()
        return value if value.lower().startswith(("http://", "https://")) else "#"

    @app.template_filter("todate")
    def todate(value):
        """A YYYY-MM-DD string as a date (for weekday/month names)."""
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    @app.template_filter("clock")
    def clock(value):
        """"19:30" -> "7:30 PM"."""
        try:
            hour, minute = (int(x) for x in str(value).split(":")[:2])
        except ValueError:
            return value or ""
        return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"

    @app.template_filter("fromjson")
    def fromjson(value):
        try:
            return json.loads(value) if value else []
        except ValueError:
            return []

    @app.context_processor
    def inject_globals():
        from .settings_store import get_setting

        try:
            group_name = get_setting("group_name")
            sending_paused = get_setting("sending_paused") == "1"
        except Exception:
            group_name, sending_paused = "A Cappella CRM", False
        return {
            "group_name": group_name,
            "sending_paused": sending_paused,
            "LEAD_STATUSES": constants.LEAD_STATUSES,
            "LEAD_CATEGORIES": constants.LEAD_CATEGORIES,
            "EMAIL_STATUSES": constants.EMAIL_STATUSES,
            "STOP_REASONS": constants.ENROLLMENT_STOP_REASONS,
            "status_label": constants.status_label,
            "category_label": constants.category_label,
            "ACTIVITY_ICONS": ICONS,
            "DRY_RUN": app.config["EMAIL_DRY_RUN"],
        }
