"""Home dashboard and the team-wide activity feed."""
from datetime import timedelta

from flask import Blueprint, current_app, g, render_template, request

from ..auth import active_users, login_required
from ..constants import LEAD_STATUSES
from ..db import query, scalar, utcnow
from ..inbox import imap_configured
from ..jobs import last_runs
from ..settings_store import local_today

bp = Blueprint("dashboard", __name__)


@bp.route("/")
@login_required
def index():
    counts = {row["status"]: row["n"] for row in query("SELECT status, COUNT(*) AS n FROM leads GROUP BY status")}
    pipeline = [(key, label, color, counts.get(key, 0)) for key, (label, color) in LEAD_STATUSES.items()]
    week_ago = (utcnow() - timedelta(days=7)).isoformat()
    contacted = scalar("SELECT COUNT(*) FROM leads WHERE last_contacted_at IS NOT NULL")
    replied = scalar("SELECT COUNT(*) FROM leads WHERE last_reply_at IS NOT NULL")
    stats = {
        "total": sum(counts.values()),
        "needs_email": scalar("SELECT COUNT(*) FROM leads WHERE (email IS NULL OR email = '' OR email_status = 'bounced') "
                              "AND opted_out = 0 AND status IN ('new', 'contacted')"),
        "active_sequences": scalar("SELECT COUNT(*) FROM enrollments WHERE status = 'active'"),
        "sent_week": scalar("SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status IN ('sent','dry_run') AND created_at >= ?", (week_ago,)),
        "replies_week": scalar("SELECT COUNT(*) FROM messages WHERE direction = 'in' AND status = 'received' AND created_at >= ?", (week_ago,)),
        "reply_rate": round(100 * replied / contacted) if contacted else None,
        "booked": counts.get("booked", 0),
    }
    today = local_today()
    follow_ups = query(
        "SELECT l.*, u.name AS owner_name FROM leads l LEFT JOIN users u ON u.id = l.owner_id "
        "WHERE l.next_follow_up IS NOT NULL AND l.next_follow_up <= ? AND l.status NOT IN ('booked','not_interested','do_not_contact') "
        "ORDER BY (l.owner_id = ?) DESC, l.next_follow_up LIMIT 15",
        (today, g.user["id"]),
    )
    new_replies = query(
        "SELECT l.id, l.name, l.status, l.last_reply_at, u.name AS owner_name FROM leads l LEFT JOIN users u ON u.id = l.owner_id "
        "WHERE l.status = 'replied' ORDER BY l.last_reply_at DESC LIMIT 10"
    )
    recent = _activity_query(limit=12)
    return render_template(
        "dashboard.html", pipeline=pipeline, stats=stats, follow_ups=follow_ups, new_replies=new_replies,
        recent=recent, runs=last_runs(), imap_ok=imap_configured(),
        smtp_ok=bool(current_app.config["SMTP_HOST"]), today=today,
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
