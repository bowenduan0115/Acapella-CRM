"""The call list: leads with no email yet, to phone (or message through their website)."""
from datetime import date, timedelta
from urllib.parse import quote_plus

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from .. import activity
from ..auth import login_required
from ..contact_roles import ask_for
from ..db import execute, now_iso, query
from ..settings_store import local_today
from ..tours import add_gig, all_tours, tours_by_lead
from .leads import _get_lead, change_status
from .tours import _clean_date, _clean_time

bp = Blueprint("calls", __name__, url_prefix="/calls")

OUTCOMES = {
    "got_email": "Got their email",
    "interested": "Interested: talking dates",
    "booked": "Booked a gig!",
    "left_message": "Left a message",
    "call_back": "Call back later",
    "sent_form": "Sent a message through their website",
    "not_interested": "Not interested",
    "wrong_number": "Wrong number / disconnected",
}
# Leads that are still worth chasing for an email.
OPEN = ("(l.email IS NULL OR l.email = '' OR l.email_status = 'bounced') AND l.opted_out = 0 "
        "AND l.status NOT IN ('not_interested', 'do_not_contact', 'booked')")


@bp.route("/")
@login_required
def index():
    tour = request.args.get("tour") or ""
    where, params = [OPEN], []
    if tour.isdigit():
        where.append("EXISTS (SELECT 1 FROM lead_tours lt WHERE lt.lead_id = l.id AND lt.tour_id = ?)")
        params.append(int(tour))
    if request.args.get("category"):
        where.append("l.category = ?")
        params.append(request.args["category"])
    rows = query(
        "SELECT l.*, "
        "(SELECT a.summary FROM activities a WHERE a.lead_id = l.id AND a.kind = 'call' ORDER BY a.id DESC LIMIT 1) AS last_call, "
        "(SELECT a.created_at FROM activities a WHERE a.lead_id = l.id AND a.kind = 'call' ORDER BY a.id DESC LIMIT 1) AS last_call_at "
        f"FROM leads l WHERE {' AND '.join(where)} "
        # Due call-backs first, then never-called, then the rest; nearest follow-up date first.
        "ORDER BY (l.next_follow_up IS NOT NULL AND l.next_follow_up <= ?) DESC, last_call_at IS NOT NULL, "
        "l.next_follow_up, l.city, l.name COLLATE NOCASE",
        (*params, local_today()))
    with_phone = [r for r in rows if r["phone"]]
    no_phone = [r for r in rows if not r["phone"]]
    return render_template(
        "calls/list.html", with_phone=with_phone, no_phone=no_phone, outcomes=OUTCOMES, ask_for=ask_for,
        tours=all_tours(), lead_tours=tours_by_lead([r["id"] for r in rows]), args=request.args,
        search_link=lambda l: "https://www.google.com/search?q=" + quote_plus(" ".join(
            p for p in (l["name"], l["city"], l["state"], "phone") if p)),
        today=local_today(), default_call_back=(date.fromisoformat(local_today()) + timedelta(days=2)).isoformat(),
    )


@bp.route("/<int:lead_id>", methods=["POST"])
@login_required
def log_call(lead_id):
    lead = _get_lead(lead_id)
    form = request.form
    outcome = form.get("outcome")
    if outcome not in OUTCOMES:
        flash("Choose how the call went.", "error")
        return redirect(request.referrer or url_for("calls.index"))
    note = form.get("note", "").strip()
    email = form.get("email", "").strip().lower()
    summary = OUTCOMES[outcome] + (f": {note}" if note else "")
    if outcome == "got_email":
        if "@" not in email:
            flash("Type the email address you were given.", "error")
            return redirect(request.referrer or url_for("calls.index"))
        updates = {"email": email, "email_status": "confirmed", "updated_at": now_iso()}
        if form.get("contact_name", "").strip():
            updates["contact_name"] = form["contact_name"].strip()
        if form.get("contact_role", "").strip():
            updates["contact_role"] = form["contact_role"].strip()
        execute(f"UPDATE leads SET {', '.join(f'{k} = ?' for k in updates)} WHERE id = ?", (*updates.values(), lead_id))
        who = ", ".join(x for x in (updates.get("contact_name"), updates.get("contact_role")) if x)
        summary = f"Got their email: {email}" + (f" ({who})" if who else "") + (f". {note}" if note else "")
        flash(f"Saved {email} for {lead['name']}. It's ready to email.", "success")
    elif outcome in ("left_message", "call_back", "sent_form"):
        when = form.get("follow_up") or (date.fromisoformat(local_today()) + timedelta(days=2 if outcome == "call_back" else 4)).isoformat()
        execute("UPDATE leads SET next_follow_up = ?, updated_at = ? WHERE id = ?", (when, now_iso(), lead_id))
        summary += f" (follow up {when})"
    elif outcome == "interested":
        if lead["status"] in ("new", "contacted", "replied"):
            change_status(lead, "negotiating")
    elif outcome == "booked":
        gig_date = _clean_date(form.get("gig_date"))
        if not gig_date:
            flash("Add the date of the gig.", "error")
            return redirect(request.referrer or url_for("calls.index"))
        tour = query("SELECT tour_id FROM lead_tours WHERE lead_id = ? ORDER BY added_at DESC LIMIT 1", (lead_id,), one=True)
        add_gig(lead_id, gig_date, _clean_time(form.get("start_time")), None, note, tour_id=tour["tour_id"] if tour else None,
                user_id=g.user["id"])
        summary = f"Booked on the phone for {gig_date}" + (f". {note}" if note else "")
        flash(f"Booked {lead['name']} for {gig_date}. 🎶 It's on the schedule.", "success")
    elif outcome == "not_interested":
        change_status(lead, "not_interested")
    elif outcome == "wrong_number":
        execute("UPDATE leads SET phone = NULL, updated_at = ? WHERE id = ?", (now_iso(), lead_id))
        summary += f" (was {lead['phone']})"
    activity.log(lead_id, "call", summary)
    back = request.form.get("back") or url_for("calls.index")
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("calls.index"))
