"""Admin settings: group details, sending rules, members, email connection."""
from zoneinfo import available_timezones

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

from .. import auth
from ..db import execute, query
from ..inbox import imap_configured, test_connection
from ..jobs import last_runs, run_all_jobs, submit
from ..mailer import send_test_email
from ..settings_store import get_settings, set_settings

bp = Blueprint("settings", __name__, url_prefix="/settings")

US_TIMEZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix",
                "America/Los_Angeles", "America/Anchorage", "Pacific/Honolulu"]


@bp.route("/", methods=["GET", "POST"])
@auth.admin_required
def general():
    if request.method == "POST":
        f = request.form
        errors = []
        try:
            start, end = int(f.get("send_window_start", 9)), int(f.get("send_window_end", 17))
            limit = int(f.get("daily_send_limit", 75))
            if not (0 <= start < end <= 24):
                errors.append("The sending window must start before it ends (hours 0–24).")
            if not 1 <= limit <= 2000:
                errors.append("Daily limit must be between 1 and 2000.")
        except ValueError:
            errors.append("Hours and limits must be whole numbers.")
        tz = f.get("timezone", "America/New_York")
        if tz not in available_timezones():
            errors.append("Unknown timezone.")
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            set_settings({
                "group_name": f.get("group_name", "").strip() or "Our A Cappella Group",
                "sender_name": f.get("sender_name", "").strip(),
                "mailing_address": f.get("mailing_address", "").strip(),
                "signature": f.get("signature", "").strip(),
                "home_base": f.get("home_base", "").strip(),
                "timezone": tz,
                "daily_send_limit": limit,
                "send_window_start": start,
                "send_window_end": end,
                "send_weekdays_only": "1" if f.get("send_weekdays_only") else "0",
            })
            flash("Settings saved.", "success")
            return redirect(url_for("settings.general"))
    from ..websites import searches_this_month

    return render_template("settings/general.html", s=get_settings(), timezones=US_TIMEZONES,
                           web_searches=searches_this_month())


@bp.route("/members")
@auth.admin_required
def members():
    users = query("SELECT * FROM users ORDER BY active DESC, name")
    return render_template("settings/members.html", users=users)


@bp.route("/members/add", methods=["POST"])
@auth.admin_required
def add_member():
    password = auth.generate_temp_password()
    try:
        auth.create_user(request.form.get("email", ""), request.form.get("name", ""), password,
                         role="admin" if request.form.get("role") == "admin" else "member")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("settings.members"))
    flash(f"Added {request.form.get('name')}. Send them the app link, their email, and this temporary password: "
          f"{password}  (it won't be shown again; they can change it under My account).", "success")
    return redirect(url_for("settings.members"))


@bp.route("/members/<int:user_id>", methods=["POST"])
@auth.admin_required
def update_member(user_id):
    user = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if user is None:
        return redirect(url_for("settings.members"))
    action = request.form.get("action")
    last_admin = user["role"] == "admin" and user["active"] and auth.admin_count() <= 1
    if action == "reset_password":
        password = auth.generate_temp_password()
        auth.set_password(user_id, password)
        flash(f"New temporary password for {user['name']}: {password}", "success")
    elif action in ("make_admin", "make_member"):
        if action == "make_member" and last_admin:
            flash("You can't remove the last admin.", "error")
        else:
            execute("UPDATE users SET role = ? WHERE id = ?", ("admin" if action == "make_admin" else "member", user_id))
            flash("Role updated.", "success")
    elif action == "deactivate":
        if last_admin or user_id == g.user["id"]:
            flash("You can't deactivate yourself or the last admin.", "error")
        else:
            execute("UPDATE users SET active = 0 WHERE id = ?", (user_id,))
            flash(f"{user['name']} can no longer log in. Their history stays in the CRM.", "success")
    elif action == "reactivate":
        execute("UPDATE users SET active = 1 WHERE id = ?", (user_id,))
        flash(f"{user['name']} can log in again.", "success")
    return redirect(url_for("settings.members"))


@bp.route("/email")
@auth.admin_required
def email():
    cfg = current_app.config
    return render_template(
        "settings/email.html", cfg=cfg, imap_ok=imap_configured(), runs=last_runs(),
        recent_runs=query("SELECT * FROM job_runs ORDER BY id DESC LIMIT 30"),
    )


@bp.route("/email/test-send", methods=["POST"])
@auth.admin_required
def test_send():
    if not current_app.config["SMTP_HOST"]:
        flash("SMTP isn't configured yet. Add the SMTP_* values to your .env file and restart the app.", "error")
    else:
        try:
            send_test_email(g.user["email"])
            flash(f"Test email sent to {g.user['email']}. Check your inbox.", "success")
        except Exception as exc:
            flash(f"Sending failed: {exc}", "error")
    return redirect(url_for("settings.email"))


@bp.route("/email/test-inbox", methods=["POST"])
@auth.admin_required
def test_inbox():
    if not imap_configured():
        flash("IMAP isn't configured yet. Add the IMAP_* values to your .env file and restart the app.", "error")
    else:
        try:
            test_connection()
            flash("Connected to the inbox.", "success")
        except Exception as exc:
            flash(f"Inbox connection failed: {exc}", "error")
    return redirect(url_for("settings.email"))


@bp.route("/run-jobs", methods=["POST"])
@auth.admin_required
def run_jobs():
    submit(run_all_jobs)
    flash("Checking the inbox and sending due emails now. Refresh in a moment to see the results.", "success")
    back = request.form.get("back") or ""
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("settings.email"))
