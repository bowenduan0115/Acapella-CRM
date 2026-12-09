"""Campaigns: email sequences (first email + automatic follow-ups)."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .. import activity
from ..auth import login_required
from ..constants import LEAD_CATEGORIES
from ..db import execute, get_db, now_iso, query
from ..mailer import MERGE_FIELDS, merge_context, render, unknown_fields
from ..outreach import stop_enrollments

bp = Blueprint("campaigns", __name__, url_prefix="/campaigns")


def _get(campaign_id):
    campaign = query("SELECT * FROM campaigns WHERE id = ?", (campaign_id,), one=True)
    if campaign is None:
        abort(404)
    return campaign


@bp.route("/")
@login_required
def index():
    campaigns = query(
        "SELECT c.*, "
        "(SELECT COUNT(*) FROM campaign_steps s WHERE s.campaign_id = c.id) AS steps, "
        "(SELECT COUNT(*) FROM enrollments e WHERE e.campaign_id = c.id) AS enrolled, "
        "(SELECT COUNT(*) FROM enrollments e WHERE e.campaign_id = c.id AND e.status = 'active') AS active_count, "
        "(SELECT COUNT(*) FROM enrollments e WHERE e.campaign_id = c.id AND e.stop_reason = 'replied') AS replied, "
        "(SELECT COUNT(*) FROM messages m JOIN enrollments e ON e.id = m.enrollment_id WHERE e.campaign_id = c.id "
        "   AND m.direction = 'out' AND m.status IN ('sent','dry_run')) AS sent "
        "FROM campaigns c ORDER BY c.active DESC, c.name"
    )
    scheduled = query("SELECT COUNT(*) AS n FROM enrollments WHERE status = 'active'", one=True)["n"]
    return render_template("campaigns/list.html", campaigns=campaigns, scheduled_count=scheduled)


def _steps_from_form(form):
    subjects, bodies, delays = form.getlist("step_subject"), form.getlist("step_body"), form.getlist("step_delay")
    steps = []
    for i, body in enumerate(bodies):
        if not body.strip():
            continue
        try:
            delay = max(0, int(delays[i] if i < len(delays) else 0))
        except ValueError:
            delay = 0
        steps.append({"subject": (subjects[i] if i < len(subjects) else "").strip(), "body": body.strip(), "delay_days": delay})
    return steps


def _validate(form, steps):
    errors = []
    if not form.get("name", "").strip():
        errors.append("Give the campaign a name.")
    if not steps:
        errors.append("Add at least one email.")
    elif not steps[0]["subject"]:
        errors.append("The first email needs a subject.")
    for i, step in enumerate(steps, start=1):
        bad = unknown_fields(step["subject"] + " " + step["body"])
        if bad:
            errors.append(f"Email {i} uses unknown merge field(s): {', '.join('{{' + b + '}}' for b in bad)}")
    return errors


def _save_steps(campaign_id, steps):
    conn = get_db()
    conn.execute("DELETE FROM campaign_steps WHERE campaign_id = ?", (campaign_id,))
    for position, step in enumerate(steps, start=1):
        conn.execute(
            "INSERT INTO campaign_steps (campaign_id, position, delay_days, subject, body) VALUES (?, ?, ?, ?, ?)",
            (campaign_id, position, step["delay_days"], step["subject"], step["body"]),
        )
    conn.commit()


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        steps = _steps_from_form(request.form)
        errors = _validate(request.form, steps)
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("campaigns/form.html", campaign=request.form, steps=steps,
                                   categories=LEAD_CATEGORIES, merge_fields=MERGE_FIELDS)
        now = now_iso()
        campaign_id = execute(
            "INSERT INTO campaigns (name, description, category, active, created_by, created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?, ?)",
            (request.form["name"].strip(), request.form.get("description", "").strip(), request.form.get("category") or None,
             g.user["id"], now, now),
        )
        _save_steps(campaign_id, steps)
        flash("Campaign created.", "success")
        return redirect(url_for("campaigns.detail", campaign_id=campaign_id))
    default_steps = [{"subject": "", "body": "", "delay_days": 0}, {"subject": "", "body": "", "delay_days": 5}]
    preset = {"category": request.args.get("category")} if request.args.get("category") in LEAD_CATEGORIES else {}
    return render_template("campaigns/form.html", campaign=preset, steps=default_steps, categories=LEAD_CATEGORIES,
                           merge_fields=MERGE_FIELDS)


@bp.route("/<int:campaign_id>/edit", methods=["GET", "POST"])
@login_required
def edit(campaign_id):
    campaign = _get(campaign_id)
    if request.method == "POST":
        steps = _steps_from_form(request.form)
        errors = _validate(request.form, steps)
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("campaigns/form.html", campaign={**dict(campaign), **request.form.to_dict()},
                                   steps=steps, categories=LEAD_CATEGORIES, merge_fields=MERGE_FIELDS)
        execute("UPDATE campaigns SET name = ?, description = ?, category = ?, updated_at = ? WHERE id = ?",
                (request.form["name"].strip(), request.form.get("description", "").strip(),
                 request.form.get("category") or None, now_iso(), campaign_id))
        _save_steps(campaign_id, steps)
        flash("Saved. Leads already in this campaign will get the updated emails for their remaining steps.", "success")
        return redirect(url_for("campaigns.detail", campaign_id=campaign_id))
    steps = [dict(s) for s in query("SELECT * FROM campaign_steps WHERE campaign_id = ? ORDER BY position", (campaign_id,))]
    return render_template("campaigns/form.html", campaign=campaign, steps=steps, categories=LEAD_CATEGORIES,
                           merge_fields=MERGE_FIELDS)


@bp.route("/<int:campaign_id>")
@login_required
def detail(campaign_id):
    campaign = _get(campaign_id)
    steps = query("SELECT * FROM campaign_steps WHERE campaign_id = ? ORDER BY position", (campaign_id,))
    enrollments = query(
        "SELECT e.*, l.name AS lead_name, l.status AS lead_status, l.email, u.name AS enrolled_by_name "
        "FROM enrollments e JOIN leads l ON l.id = e.lead_id LEFT JOIN users u ON u.id = e.enrolled_by "
        "WHERE e.campaign_id = ? ORDER BY e.status = 'active' DESC, e.updated_at DESC", (campaign_id,))
    preview_lead_id = request.args.get("preview", type=int)
    preview_lead = query("SELECT * FROM leads WHERE id = ?", (preview_lead_id,), one=True) if preview_lead_id else None
    if preview_lead is None:
        preview_lead = query("SELECT * FROM leads WHERE category = ? ORDER BY updated_at DESC LIMIT 1",
                             (campaign["category"] or "",), one=True) or query(
            "SELECT * FROM leads ORDER BY updated_at DESC LIMIT 1", one=True)
    ctx = merge_context(preview_lead) if preview_lead else None
    previews = [
        {"subject": render(s["subject"], ctx) if ctx else s["subject"],
         "body": render(s["body"], ctx) if ctx else s["body"]}
        for s in steps
    ]
    return render_template("campaigns/detail.html", campaign=campaign, steps=steps, previews=previews,
                           enrollments=enrollments, preview_lead=preview_lead)


@bp.route("/<int:campaign_id>/toggle", methods=["POST"])
@login_required
def toggle(campaign_id):
    campaign = _get(campaign_id)
    execute("UPDATE campaigns SET active = ?, updated_at = ? WHERE id = ?",
            (0 if campaign["active"] else 1, now_iso(), campaign_id))
    flash("Campaign paused. No emails will go out from it until you resume it." if campaign["active"]
          else "Campaign resumed.", "success")
    return redirect(url_for("campaigns.detail", campaign_id=campaign_id))


@bp.route("/<int:campaign_id>/delete", methods=["POST"])
@login_required
def delete(campaign_id):
    campaign = _get(campaign_id)
    for row in query("SELECT lead_id FROM enrollments WHERE campaign_id = ? AND status = 'active'", (campaign_id,)):
        stop_enrollments(row["lead_id"], "campaign_deleted", user_id=g.user["id"])
    execute("DELETE FROM campaigns WHERE id = ?", (campaign_id,))
    activity.log(None, "deleted", f"Deleted campaign “{campaign['name']}”")
    flash("Campaign deleted. Emails already sent stay in each lead's history.", "success")
    return redirect(url_for("campaigns.index"))
