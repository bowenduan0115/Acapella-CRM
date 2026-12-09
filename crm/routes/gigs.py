"""Gigs: book a performance from any venue's page, and see everything coming up."""
from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from .. import activity
from ..auth import login_required
from ..db import execute, query
from ..gigs import ics_calendar, upcoming_gigs
from ..settings_store import get_setting, local_today
from ..tours import add_gig
from .tours import _back, _clean_date, _clean_time

bp = Blueprint("gigs", __name__, url_prefix="/gigs")


@bp.route("/")
@login_required
def index():
    gigs = upcoming_gigs(local_today())
    past = query("SELECT gg.*, l.name AS venue, l.city, t.name AS tour_name FROM gigs gg JOIN leads l ON l.id = gg.lead_id "
                 "LEFT JOIN tours t ON t.id = gg.tour_id WHERE gg.gig_date < ? ORDER BY gg.gig_date DESC LIMIT 50",
                 (local_today(),))
    return render_template("gigs/list.html", gigs=gigs, past=past, today=local_today())


@bp.route("/new", methods=["POST"])
@login_required
def new():
    lead_id = request.form.get("lead_id", type=int)
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True) if lead_id else None
    if lead is None:
        abort(404)
    gig_date = _clean_date(request.form.get("gig_date"))
    back = _back(url_for("leads.detail", lead_id=lead_id))
    if not gig_date:
        flash("Pick the date of the gig.", "error")
        return redirect(back)
    tour_id = request.form.get("tour_id", type=int)
    if tour_id and not query("SELECT 1 FROM lead_tours WHERE lead_id = ? AND tour_id = ?", (lead_id, tour_id), one=True):
        tour_id = None
    add_gig(lead_id, gig_date, _clean_time(request.form.get("start_time")), _clean_time(request.form.get("end_time")),
            request.form.get("notes", "").strip(), tour_id=tour_id, user_id=g.user["id"])
    flash(f"Booked {lead['name']}. 🎶", "success")
    return redirect(back)


@bp.route("/<int:gig_id>/delete", methods=["POST"])
@login_required
def delete(gig_id):
    gig = query("SELECT gg.*, l.name AS venue FROM gigs gg JOIN leads l ON l.id = gg.lead_id WHERE gg.id = ?",
                (gig_id,), one=True)
    if gig is None:
        abort(404)
    execute("DELETE FROM gigs WHERE id = ?", (gig_id,))
    activity.log(gig["lead_id"], "gig_cancelled", f"Gig on {gig['gig_date']} removed from the schedule", user_id=g.user["id"])
    flash(f"Removed the gig at {gig['venue']} on {gig['gig_date']}. The venue is still marked booked; "
          "change its status if the booking fell through.", "success")
    return redirect(_back(url_for("gigs.index")))


@bp.route("/calendar.ics")
@login_required
def calendar():
    gigs = query("SELECT gg.*, l.name AS venue, l.address, l.city, l.state, l.contact_name, l.phone, l.email "
                 "FROM gigs gg JOIN leads l ON l.id = gg.lead_id ORDER BY gg.gig_date")
    body = ics_calendar(gigs, f"{get_setting('group_name') or 'Our'} gigs")
    return Response(body, mimetype="text/calendar", headers={"Content-Disposition": 'attachment; filename="gigs.ics"'})
