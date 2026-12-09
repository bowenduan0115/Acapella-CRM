"""Home dashboard and the team-wide activity feed."""
from datetime import timedelta

from flask import Blueprint, current_app, g, render_template, request

from ..auth import active_users, login_required
from ..gigs import upcoming_gigs
from ..db import query, scalar, utcnow
from ..inbox import imap_configured
from ..jobs import last_runs
from ..settings_store import local_today

bp = Blueprint("dashboard", __name__)


@bp.route("/")
@login_required
def index():
    """Today: what needs doing (replies, calls, follow-ups), what's coming up (gigs), and each tour's progress."""
    today = local_today()
    replies = query(
        "SELECT l.id, l.name, l.status, l.last_reply_at, l.contact_name, u.name AS owner_name FROM leads l "
        "LEFT JOIN users u ON u.id = l.owner_id WHERE l.status = 'replied' ORDER BY l.last_reply_at DESC LIMIT 10")
    # Reminders that are due, mine first: no usable email means it's a call.
    due = query(
        "SELECT l.*, u.name AS owner_name, "
        "(l.email IS NULL OR l.email = '' OR l.email_status = 'bounced') AS needs_call FROM leads l "
        "LEFT JOIN users u ON u.id = l.owner_id "
        "WHERE l.next_follow_up IS NOT NULL AND l.next_follow_up <= ? "
        "AND l.status NOT IN ('booked', 'not_interested', 'do_not_contact') "
        "ORDER BY (l.owner_id = ?) DESC, l.next_follow_up LIMIT 20", (today, g.user["id"]))
    ready = scalar(
        "SELECT COUNT(*) FROM leads l WHERE l.email IS NOT NULL AND l.email != '' AND l.email_status != 'bounced' "
        "AND l.opted_out = 0 AND l.status = 'new' AND l.last_contacted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM enrollments e WHERE e.lead_id = l.id AND e.status = 'active')")
    to_call = scalar(
        "SELECT COUNT(*) FROM leads l WHERE (l.email IS NULL OR l.email = '' OR l.email_status = 'bounced') "
        "AND l.opted_out = 0 AND l.status NOT IN ('not_interested', 'do_not_contact', 'booked') "
        "AND (COALESCE(l.phone, '') != '' OR l.contact_form_url IS NOT NULL)")
    tours = query(
        "SELECT t.*, "
        "(SELECT COUNT(*) FROM lead_tours lt WHERE lt.tour_id = t.id) AS venues, "
        "(SELECT COUNT(*) FROM tour_stops s WHERE s.tour_id = t.id) AS stops, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND (l.last_contacted_at IS NOT NULL OR l.status != 'new')) AS contacted, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND l.status IN ('replied', 'negotiating', 'booked')) AS replied, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND l.status = 'booked') AS booked, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND l.email IS NOT NULL AND l.email != '' AND l.email_status != 'bounced' AND l.opted_out = 0 "
        "   AND l.status = 'new' AND l.last_contacted_at IS NULL AND NOT EXISTS "
        "   (SELECT 1 FROM enrollments e WHERE e.lead_id = l.id AND e.status = 'active')) AS ready "
        "FROM tours t WHERE t.archived = 0 AND (t.end_date IS NULL OR t.end_date >= ?) "
        "ORDER BY t.start_date IS NULL, t.start_date, t.name COLLATE NOCASE", (today,))
    week_ago = (utcnow() - timedelta(days=7)).isoformat()
    stats = {
        "sent_week": scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status IN ('sent','dry_run') "
                            "AND created_at >= ?", (week_ago,)),
        "replies_week": scalar("SELECT COUNT(*) FROM messages WHERE direction = 'in' AND status = 'received' "
                               "AND created_at >= ?", (week_ago,)),
        "calls_week": scalar("SELECT COUNT(*) FROM activities WHERE kind = 'call' AND created_at >= ?", (week_ago,)),
        "total": scalar("SELECT COUNT(*) FROM leads"),
    }
    return render_template(
        "dashboard.html", replies=replies, due=due, ready=ready, to_call=to_call, tours=tours,
        gigs=upcoming_gigs(today, limit=6), stats=stats, recent=_activity_query(limit=10), today=today,
        imap_ok=imap_configured(), smtp_ok=bool(current_app.config["SMTP_HOST"]), runs=last_runs(),
    )


def _activity_query(limit=50, offset=0, user_id=None, kind=None):
    sql = ("SELECT a.*, u.name AS user_name, l.name AS lead_name FROM activities a "
           "LEFT JOIN users u ON u.id = a.user_id LEFT JOIN leads l ON l.id = a.lead_id WHERE 1=1")
    args = []
    if user_id == "system":
        sql += " AND a.user_id IS NULL"
    elif user_id:
        sql += " AND a.user_id = ?"
        args.append(user_id)
    if kind:
        sql += " AND a.kind = ?"
        args.append(kind)
    sql += " ORDER BY a.created_at DESC, a.id DESC LIMIT ? OFFSET ?"
    return query(sql, (*args, limit, offset))


@bp.route("/activity")
@login_required
def activity_feed():
    page = max(1, request.args.get("page", 1, type=int))
    user_id = request.args.get("user") or None
    kind = request.args.get("kind") or None
    rows = _activity_query(limit=101, offset=(page - 1) * 100, user_id=user_id, kind=kind)
    kinds = [r["kind"] for r in query("SELECT DISTINCT kind FROM activities ORDER BY kind")]
    return render_template("activity.html", rows=rows[:100], has_more=len(rows) > 100, page=page,
                           users=active_users(), kinds=kinds, user_filter=user_id or "", kind_filter=kind or "")
