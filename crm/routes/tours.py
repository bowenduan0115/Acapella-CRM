"""Tours: create trips and see how outreach for each one is going."""
from datetime import date

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .. import activity
from ..auth import login_required
from ..db import execute, now_iso, query
from ..sourcing import SourcingError
from ..tours import add_leads, get_tour, leads_by_location

bp = Blueprint("tours", __name__, url_prefix="/tours")


def _get(tour_id):
    tour = get_tour(tour_id)
    if tour is None:
        abort(404)
    return tour


def _clean_date(value):
    value = (value or "").strip()
    try:
        return date.fromisoformat(value).isoformat() if value else None
    except ValueError:
        return None


@bp.route("/")
@login_required
def index():
    tours = query(
        "SELECT t.*, "
        "(SELECT COUNT(*) FROM lead_tours lt WHERE lt.tour_id = t.id) AS leads, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND (l.email IS NULL OR l.email = '')) AS no_email, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND (l.last_contacted_at IS NOT NULL OR l.status != 'new')) AS contacted, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND (l.last_reply_at IS NOT NULL OR l.status IN ('replied', 'negotiating', 'booked'))) AS replied, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = t.id "
        "   AND l.status = 'booked') AS booked, "
        "(SELECT COUNT(*) FROM searches s WHERE s.tour_id = t.id) AS stops "
        "FROM tours t ORDER BY t.archived, t.start_date IS NULL, t.start_date DESC, t.name COLLATE NOCASE"
    )
    untoured = query("SELECT COUNT(*) AS n FROM leads l WHERE NOT EXISTS "
                     "(SELECT 1 FROM lead_tours lt WHERE lt.lead_id = l.id)", one=True)["n"]
    return render_template("tours/list.html", tours=tours, untoured=untoured)


def _save(tour=None):
    form = request.form
    name = form.get("name", "").strip()
    start, end = _clean_date(form.get("start_date")), _clean_date(form.get("end_date"))
    if not name:
        flash("Give the tour a name.", "error")
        return None
    if start and end and end < start:
        flash("The tour can't end before it starts.", "error")
        return None
    notes = form.get("notes", "").strip() or None
    now = now_iso()
    if tour is None:
        tour_id = execute(
            "INSERT INTO tours (name, start_date, end_date, notes, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (name, start, end, notes, g.user["id"], now, now))
        activity.log(None, "tour_created", f"Created tour “{name}”")
        return tour_id
    execute("UPDATE tours SET name = ?, start_date = ?, end_date = ?, notes = ?, updated_at = ? WHERE id = ?",
            (name, start, end, notes, now, tour["id"]))
    return tour["id"]


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        tour_id = _save()
        if tour_id:
            flash("Tour created. Next: find venues near each stop and add them to it.", "success")
            return redirect(url_for("leads.index", tour=tour_id))
        return render_template("tours/form.html", tour=request.form)
    return render_template("tours/form.html", tour={})


@bp.route("/<int:tour_id>/edit", methods=["GET", "POST"])
@login_required
def edit(tour_id):
    tour = _get(tour_id)
    if request.method == "POST":
        if _save(tour):
            flash("Tour saved.", "success")
            return redirect(url_for("leads.index", tour=tour_id))
        return render_template("tours/form.html", tour={**dict(tour), **request.form.to_dict()})
    return render_template("tours/form.html", tour=tour)


@bp.route("/<int:tour_id>/archive", methods=["POST"])
@login_required
def archive(tour_id):
    tour = _get(tour_id)
    execute("UPDATE tours SET archived = ?, updated_at = ? WHERE id = ?", (0 if tour["archived"] else 1, now_iso(), tour_id))
    flash(f"{'Restored' if tour['archived'] else 'Archived'} “{tour['name']}”.", "success")
    return redirect(url_for("tours.index"))


@bp.route("/<int:tour_id>/delete", methods=["POST"])
@login_required
def delete(tour_id):
    tour = _get(tour_id)
    execute("DELETE FROM tours WHERE id = ?", (tour_id,))
    activity.log(None, "tour_deleted", f"Deleted tour “{tour['name']}” (its leads were kept)")
    flash(f"Deleted the tour “{tour['name']}”. Its leads are still in the CRM.", "success")
    return redirect(url_for("tours.index"))


def _location_args(source):
    try:
        miles = min(200.0, max(0.5, float(source.get("miles") or 10)))
    except ValueError:
        miles = 10.0
    return {
        "mode": source.get("mode") if source.get("mode") in ("near", "search", "place") else "near",
        "place": (source.get("place") or "").strip(),
        "miles": miles,
        "search_id": int(source["search_id"]) if (source.get("search_id") or "").isdigit() else None,
        "city": (source.get("city") or "").strip(),
        "state": (source.get("state") or "").strip(),
        "only_untoured": source.get("only_untoured") == "1",
    }


def _location_problem(args):
    if args["mode"] == "near" and not args["place"]:
        return "Enter a city, address or ZIP to measure from."
    if args["mode"] == "search" and not args["search_id"]:
        return "Pick one of your searches."
    if args["mode"] == "place" and not (args["city"] or args["state"]):
        return "Enter a city, a state, or both."
    return None


@bp.route("/<int:tour_id>/add-by-location", methods=["GET", "POST"])
@login_required
def add_by_location(tour_id):
    """Add every lead in an area to a tour: preview first, then confirm."""
    tour = _get(tour_id)
    source = request.form if request.method == "POST" else request.args
    args = _location_args(source)
    searches = query("SELECT id, location_query, radius_miles, created_at, "
                     "(SELECT COUNT(*) FROM leads l WHERE l.search_id = s.id) AS leads FROM searches s "
                     "WHERE status IN ('done', 'finding_emails') ORDER BY created_at DESC LIMIT 100")
    leads, info, problem = None, {}, None
    if request.method == "POST" or source.get("preview"):
        problem = _location_problem(args)
        if problem is None:
            try:
                leads, info = leads_by_location(**args)
            except SourcingError as exc:
                problem = str(exc)
        if problem:
            flash(problem, "error")
    if request.method == "POST" and leads is not None:
        added = add_leads([l["id"] for l in leads], tour_id, user_id=g.user["id"])
        already = len(leads) - added
        flash(f"Added {added} lead{'s' if added != 1 else ''} to “{tour['name']}”"
              + (f" ({already} {'were' if already != 1 else 'was'} already on it)." if already else "."), "success")
        return redirect(url_for("leads.index", tour=tour_id))
    on_tour = set()
    if leads:
        on_tour = {r["lead_id"] for r in query("SELECT lead_id FROM lead_tours WHERE tour_id = ?", (tour_id,))}
    return render_template("tours/add_by_location.html", tour=tour, args=args, searches=searches,
                           leads=leads, info=info, on_tour=on_tour)
