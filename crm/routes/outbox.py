"""Scheduled emails: confirm before scheduling a batch, see what's coming, cancel or pause."""
from datetime import datetime

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

from ..auth import login_required
from ..db import query
from ..mailer import merge_context, render
from ..outreach import (campaign_steps, cancel_batch, create_batch, enroll_leads, fmt_when, stop_enrollments,
                        venue_timezone)
from ..settings_store import get_settings, set_settings

bp = Blueprint("outbox", __name__, url_prefix="/scheduled")


def _safe_back(value, default):
    return value if value and value.startswith("/") and not value.startswith("//") else default


def confirm_page(ids, campaign_id, back, tour_id=None):
    """The "are you sure?" page before scheduling emails to several venues (also used by the Venues list)."""
    campaign = query("SELECT * FROM campaigns WHERE id = ?", (campaign_id,), one=True) if campaign_id else None
    steps = campaign_steps(campaign_id) if campaign else []
    if campaign is None or not steps:
        flash("Pick an email sequence that has at least one email.", "error")
        return redirect(back)
    plan = enroll_leads(ids, campaign_id, check_only=True)
    settings = get_settings()
    leads = {l["id"]: l for l in query(f"SELECT * FROM leads WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
    rows = []
    for lead_id in plan["enrolled"]:
        lead = leads[lead_id]
        rows.append({"lead": lead, "when": fmt_when(plan["first_send"][lead_id], venue_timezone(lead, settings)),
                     "at": plan["first_send"][lead_id]})
    rows.sort(key=lambda r: (r["at"], r["lead"]["name"]))
    preview = None
    if rows:
        ctx = merge_context(rows[0]["lead"], settings)
        first = steps[0]
        preview = {"venue": rows[0]["lead"]["name"], "subject": render(first["subject"], ctx).strip()
                   or f"Performance inquiry for {rows[0]['lead']['name']}", "body": render(first["body"], ctx)}
    limit = int(settings.get("daily_send_limit") or 0)
    return render_template("outbox/confirm.html", campaign=campaign, steps=steps, rows=rows, skipped=plan["skipped"],
                           preview=preview, back=back, tour_id=tour_id, daily_limit=limit,
                           days_needed=-(-len(rows) // limit) if limit else 1,
                           dry_run=current_app.config.get("EMAIL_DRY_RUN"),
                           paused=settings.get("sending_paused") == "1")


@bp.route("/confirm", methods=["POST"])
@login_required
def confirm():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    back = _safe_back(request.form.get("back"), url_for("outbox.index"))
    if not ids:
        flash("Select at least one venue first.", "error")
        return redirect(back)
    return confirm_page(ids, request.form.get("campaign_id", type=int), back, request.form.get("tour_id", type=int))


@bp.route("/create", methods=["POST"])
@login_required
def create():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    campaign_id = request.form.get("campaign_id", type=int)
    back = _safe_back(request.form.get("back"), url_for("outbox.index"))
    if not ids or not campaign_id:
        flash("Nothing to schedule.", "error")
        return redirect(back)
    batch_id = create_batch(campaign_id, g.user["id"], request.form.get("tour_id", type=int))
    try:
        result = enroll_leads(ids, campaign_id, user_id=g.user["id"], batch_id=batch_id)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(back)
    n = len(result["enrolled"])
    if not n:
        flash("Nothing was scheduled: " + ", ".join(sorted({r for _, r in result["skipped"]})) + ".", "error")
        return redirect(back)
    first_id = min(result["first_send"], key=result["first_send"].get)
    first_lead = query("SELECT * FROM leads WHERE id = ?", (first_id,), one=True)
    when = fmt_when(result["first_send"][first_id], venue_timezone(first_lead, get_settings()))
    if "/reach-out" in back:   # working through a tour one venue type at a time: carry on there
        flash(f"Scheduled {n} venue{'s' if n != 1 else ''}. The first emails go out {when}; "
              "see or cancel them under Emails → Scheduled until then.", "success")
        return redirect(back)
    flash(f"Scheduled {n} venue{'s' if n != 1 else ''}. The first emails go out {when}; "
          "you can cancel any of them here until then.", "success")
    return redirect(url_for("outbox.index") + f"#batch-{batch_id}")


def _scheduled():
    """Every email still to go out, grouped by batch."""
    rows = query(
        "SELECT e.id, e.lead_id, e.batch_id, e.next_send_at, e.steps_sent, e.campaign_id, c.name AS campaign, "
        "c.active AS campaign_active, l.name AS venue, l.email, l.contact_name, l.state, l.lon, l.city, "
        "(SELECT COUNT(*) FROM campaign_steps s WHERE s.campaign_id = e.campaign_id) AS step_count "
        "FROM enrollments e JOIN leads l ON l.id = e.lead_id JOIN campaigns c ON c.id = e.campaign_id "
        "WHERE e.status = 'active' ORDER BY e.next_send_at, l.name")
    settings = get_settings()
    batches = {}
    for r in rows:
        at = datetime.fromisoformat(r["next_send_at"]) if r["next_send_at"] else None
        item = dict(r, when=fmt_when(at, venue_timezone(r, settings)) if at else "—",
                    first=r["steps_sent"] == 0)
        batches.setdefault(r["batch_id"], []).append(item)
    info = {b["id"]: b for b in query(
        "SELECT b.*, u.name AS by_name, t.name AS tour_name FROM email_batches b LEFT JOIN users u ON u.id = b.created_by "
        "LEFT JOIN tours t ON t.id = b.tour_id")}
    groups = []
    for batch_id, items in batches.items():
        b = info.get(batch_id)
        sent = query("SELECT COUNT(*) AS n FROM messages m JOIN enrollments e ON e.id = m.enrollment_id "
                     "WHERE e.batch_id = ?", (batch_id,), one=True)["n"] if batch_id else 0
        groups.append({"id": batch_id, "info": b, "items": items, "sent": sent,
                       "first_due": sum(1 for i in items if i["first"])})
    groups.sort(key=lambda grp: grp["items"][0]["next_send_at"] or "")
    return groups


@bp.route("/")
@login_required
def index():
    settings = get_settings()
    return render_template("outbox/index.html", groups=_scheduled(), paused=settings.get("sending_paused") == "1",
                           dry_run=current_app.config.get("EMAIL_DRY_RUN"), settings=settings)


@bp.route("/batch/<int:batch_id>/cancel", methods=["POST"])
@login_required
def cancel(batch_id):
    n = cancel_batch(batch_id, user_id=g.user["id"])
    flash(f"Cancelled {n} venue{'s' if n != 1 else ''}' emails from that batch. Nothing more goes out to them from it.", "success")
    return redirect(url_for("outbox.index"))


@bp.route("/<int:enrollment_id>/cancel", methods=["POST"])
@login_required
def cancel_one(enrollment_id):
    row = query("SELECT e.lead_id, l.name FROM enrollments e JOIN leads l ON l.id = e.lead_id WHERE e.id = ?",
                (enrollment_id,), one=True)
    if row:
        stop_enrollments(row["lead_id"], "cancelled", user_id=g.user["id"], enrollment_id=enrollment_id)
        flash(f"Cancelled the emails to {row['name']}.", "success")
    return redirect(_safe_back(request.form.get("back"), url_for("outbox.index")))


@bp.route("/pause", methods=["POST"])
@login_required
def pause():
    paused = request.form.get("paused") == "1"
    set_settings({"sending_paused": "1" if paused else "0"})
    flash("All sending is paused. Nothing goes out until you resume." if paused
          else "Sending resumed. Emails that came due while paused go out at the next morning slot or within sending hours.",
          "success")
    return redirect(_safe_back(request.form.get("back"), url_for("outbox.index")))
