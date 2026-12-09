"""Group-wide settings stored in the database and editable on the Settings page."""
from .db import get_db, query

DEFAULTS = {
    "group_name": "Our A Cappella Group",
    "sender_name": "",  # name shown in the From: line; defaults to the group name
    "mailing_address": "",  # required in commercial email (CAN-SPAM)
    "signature": "",
    "home_base": "",  # default location for lead searches
    "timezone": "America/New_York",
    "daily_send_limit": "75",
    "send_window_start": "9",  # hour, in the group's timezone
    "send_window_end": "17",
    "send_weekdays_only": "1",
    "sending_paused": "0",  # emergency stop: nothing is sent while "1"
}


def get_settings():
    values = dict(DEFAULTS)
    for row in query("SELECT key, value FROM settings"):
        if row["value"] is not None:
            values[row["key"]] = row["value"]
    return values


def get_setting(key):
    row = query("SELECT value FROM settings WHERE key = ?", (key,), one=True)
    if row is None or row["value"] is None:
        return DEFAULTS.get(key)
    return row["value"]


def set_settings(values):
    conn = get_db()
    for key, value in values.items():
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, None if value is None else str(value)),
        )
    conn.commit()


def set_setting(key, value):
    set_settings({key: value})


def group_tz():
    from zoneinfo import ZoneInfo

    try:
        return ZoneInfo(get_setting("timezone") or "America/New_York")
    except Exception:
        return ZoneInfo("America/New_York")


def local_today():
    """Today's date (YYYY-MM-DD) in the group's timezone."""
    from datetime import datetime

    return datetime.now(group_tz()).date().isoformat()


def int_setting(settings, key):
    try:
        return int(settings.get(key) or DEFAULTS[key])
    except (TypeError, ValueError):
        return int(DEFAULTS[key])

