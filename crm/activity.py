"""The activity log: every action on a lead (by a member or by the system)
is recorded here, which powers lead timelines and the team activity feed."""
from flask import g, has_request_context

from .db import execute, now_iso

_UNSET = object()


def log(lead_id, kind, summary, user_id=_UNSET, commit=True):
    """Record an activity. `user_id` defaults to the logged-in member;
    pass `user_id=None` for things the system did automatically."""
    if user_id is _UNSET:
        user = g.get("user") if has_request_context() else None
        user_id = user["id"] if user else None
    return execute(
        "INSERT INTO activities (lead_id, user_id, kind, summary, created_at) VALUES (?, ?, ?, ?, ?)",
        (lead_id, user_id, kind, summary, now_iso()),
        commit=commit,
    )


# Icons for the timeline, by activity kind.
ICONS = {
    "created": "＋",
    "updated": "✎",
    "status_changed": "➜",
    "owner_changed": "👤",
    "note": "📝",
    "email_sent": "✉",
    "email_failed": "⚠",
    "reply_received": "↩",
    "bounce": "⚠",
    "opted_out": "⛔",
    "enrolled": "▶",
    "enrollment_stopped": "■",
    "enrollment_completed": "✓",
    "email_found": "🔍",
    "email_not_found": "🔍",
    "deleted": "🗑",
    "call": "☎",
    "tour_added": "🗺",
    "tour_removed": "🗺",
    "tour_created": "🗺",
    "tour_deleted": "🗑",
    "gig_booked": "🎤",
    "gig_cancelled": "✕",
}
