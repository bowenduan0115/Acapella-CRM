"""Tours: plan a trip as stops, find venues around each stop, reach out, and keep the schedule.

A tour page has four tabs that follow the work: Stops (where and when; adding a stop
searches around it), Venues (what was found, by stop), Reach out (who to email, who to
call, who's waiting on us) and Schedule (booked gigs).
"""
import json
from datetime import date

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for

from .. import activity
from ..auth import active_users, login_required
from ..constants import LEAD_STATUSES, category_label
from ..db import execute, now_iso, query
from ..settings_store import get_setting, local_today
from ..sourcing import SEARCHABLE_CATEGORIES, SourcingError, wants_high_end
from ..tours import (add_gig, add_leads, create_stop, excluded_leads, get_stop, get_tour, leads_by_location,
                     remove_leads, search_stop, tour_gigs, tour_stops)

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
        "(SELECT COUNT(*) FROM tour_stops s WHERE s.tour_id = t.id) AS stops, "
        "(SELECT COUNT(*) FROM gigs gg WHERE gg.tour_id = t.id) AS gigs "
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
            flash("Tour created. Next: add its first stop, and we'll find venues around it.", "success")
            return redirect(url_for("tours.detail", tour_id=tour_id))
        return render_template("tours/form.html", tour=request.form)
    return render_template("tours/form.html", tour={})


@bp.route("/<int:tour_id>/edit", methods=["GET", "POST"])
@login_required
def edit(tour_id):
    tour = _get(tour_id)
    if request.method == "POST":
        if _save(tour):
            flash("Tour saved.", "success")
            return redirect(url_for("tours.detail", tour_id=tour_id))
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
        return redirect(url_for("tours.venues", tour_id=tour_id))
    on_tour = set()
    if leads:
        on_tour = {r["lead_id"] for r in query("SELECT lead_id FROM lead_tours WHERE tour_id = ?", (tour_id,))}
    return render_template("tours/add_by_location.html", tour=tour, args=args, searches=searches,
                           leads=leads, info=info, on_tour=on_tour)


# ---------------------------------------------------------------- the tour page


def _tour_venues(tour_id):
    return query(
        "SELECT l.*, lt.stop_id, u.name AS owner_name, "
        "(SELECT COUNT(*) FROM enrollments e WHERE e.lead_id = l.id AND e.status = 'active') AS emailing, "
        "(SELECT MIN(e.next_send_at) FROM enrollments e WHERE e.lead_id = l.id AND e.status = 'active' "
        "AND e.steps_sent = 0) AS first_email_at, "
        "(SELECT MIN(gg.gig_date) FROM gigs gg WHERE gg.lead_id = l.id AND gg.tour_id = lt.tour_id) AS gig_date "
        "FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id LEFT JOIN users u ON u.id = l.owner_id "
        "WHERE lt.tour_id = ? ORDER BY l.name COLLATE NOCASE", (tour_id,))


def _usable_email(l):
    return bool(l["email"]) and l["email_status"] != "bounced" and not l["opted_out"]


def outreach_buckets(venues):
    """Sort a tour's venues by what to do next."""
    b = {k: [] for k in ("reply", "ready", "waiting", "call", "nothing", "booked", "closed")}
    for l in venues:
        if l["status"] == "booked":
            b["booked"].append(l)
        elif l["status"] in ("not_interested", "do_not_contact") or l["opted_out"]:
            b["closed"].append(l)
        elif l["status"] in ("replied", "negotiating"):
            b["reply"].append(l)
        elif _usable_email(l) and (l["emailing"] or l["last_contacted_at"] or l["status"] == "contacted"):
            b["waiting"].append(l)
        elif _usable_email(l):
            b["ready"].append(l)
        elif l["phone"] or l["contact_form_url"]:
            b["call"].append(l)
        else:
            b["nothing"].append(l)
    return b


def _tour_page(tour, tab, **extra):
    venues = extra.pop("venues", None)
    if venues is None:
        venues = _tour_venues(tour["id"])
    shown = extra.pop("shown_venues", None)   # a filtered page: the tabs still count every venue
    buckets = outreach_buckets(venues)
    counts = {k: len(v) for k, v in buckets.items()}
    if shown is not None:
        buckets = outreach_buckets(shown)
    counts["venues"] = len(venues)
    counts["gigs"] = query("SELECT COUNT(*) AS n FROM gigs WHERE tour_id = ?", (tour["id"],), one=True)["n"]
    return render_template(f"tours/{tab}.html", tour=tour, tab=tab, counts=counts, buckets=buckets,
                           venues=venues, **extra)


@bp.route("/<int:tour_id>")
@login_required
def detail(tour_id):
    tour = _get(tour_id)
    stops = tour_stops(tour_id)
    last = stops[-1] if stops else None
    default_categories = json.loads(last["categories"]) if last else ["school", "library", "senior_living"]
    return _tour_page(tour, "stops", stops=stops, categories=SEARCHABLE_CATEGORIES,
                      default_categories=default_categories, default_radius=last["radius_miles"] if last else 10,
                      max_radius=current_app.config["MAX_RADIUS_MILES"],
                      searching=any(s["search_status"] in ("pending", "running", "finding_emails") for s in stops))


def _stop_form():
    form = request.form
    try:
        radius = float(form.get("radius") or 10)
    except ValueError:
        radius = 10.0
    return {
        "place": form.get("place", "").strip(),
        "start_date": _clean_date(form.get("start_date")),
        "end_date": _clean_date(form.get("end_date")),
        "radius": radius,
        "categories": [c for c in form.getlist("categories") if c in SEARCHABLE_CATEGORIES],
        "notes": form.get("notes", "").strip() or None,
        "high_end": wants_high_end(form),
    }


def _stop_problem(f):
    max_radius = current_app.config["MAX_RADIUS_MILES"]
    if not f["place"]:
        return "Enter the city or address of the stop."
    if not f["categories"]:
        return "Pick at least one type of venue."
    if not 0.5 <= f["radius"] <= max_radius:
        return f"Search between 0.5 and {max_radius:g} miles around the stop."
    if f["start_date"] and f["end_date"] and f["end_date"] < f["start_date"]:
        return "The stop can't end before it starts."
    return None


@bp.route("/<int:tour_id>/stops", methods=["POST"])
@login_required
def add_stop(tour_id):
    tour = _get(tour_id)
    f = _stop_form()
    problem = _stop_problem(f)
    if problem:
        flash(problem, "error")
        return redirect(url_for("tours.detail", tour_id=tour_id))
    stop_id = create_stop(tour_id, f["place"], f["start_date"], f["end_date"], f["radius"], f["categories"], f["notes"],
                          high_end=f["high_end"])
    search_stop(get_stop(stop_id), g.user["id"])
    activity.log(None, "tour_created", f"Added the stop {f['place']} to “{tour['name']}”")
    flash(f"Added {f['place']}. Finding venues within {f['radius']:g} miles; they join the tour as they're found, "
          "and emails fill in over the next few minutes.", "success")
    return redirect(url_for("tours.detail", tour_id=tour_id))


def _get_stop(tour_id, stop_id):
    stop = get_stop(stop_id)
    if stop is None or stop["tour_id"] != tour_id:
        abort(404)
    return stop


@bp.route("/<int:tour_id>/stops/<int:stop_id>/edit", methods=["GET", "POST"])
@login_required
def edit_stop(tour_id, stop_id):
    tour = _get(tour_id)
    stop = _get_stop(tour_id, stop_id)
    if request.method == "POST":
        f = _stop_form()
        f["place"] = f["place"] or stop["place"]
        f["categories"] = f["categories"] or json.loads(stop["categories"])
        f["radius"] = stop["radius_miles"]
        problem = _stop_problem(f)
        if problem:
            flash(problem, "error")
        else:
            execute("UPDATE tour_stops SET place = ?, start_date = ?, end_date = ?, categories = ?, notes = ?, high_end = ? "
                    "WHERE id = ?", (f["place"], f["start_date"], f["end_date"], json.dumps(f["categories"]), f["notes"],
                                     1 if f["high_end"] else 0, stop_id))
            # New kinds of venues: search for just those, at the stop's current radius.
            before = set(json.loads(stop["categories"] or "[]"))
            added = [c for c in f["categories"] if c not in before]
            if added:
                search_stop(get_stop(stop_id), g.user["id"], categories=added)
                kinds = ", ".join(SEARCHABLE_CATEGORIES[c] for c in added)
                flash(f"Stop saved. Searching {stop['radius_miles']:g} miles around {f['place']} for {kinds}; "
                      "they join the tour as they're found.", "success")
            else:
                flash("Stop saved.", "success")
            return redirect(url_for("tours.detail", tour_id=tour_id))
    return render_template("tours/stop_form.html", tour=tour, stop=stop, categories=SEARCHABLE_CATEGORIES,
                           chosen=json.loads(stop["categories"]))


@bp.route("/<int:tour_id>/stops/<int:stop_id>/again", methods=["POST"])
@login_required
def search_again(tour_id, stop_id):
    """Search a stop again at the same radius (picks up venues the map has added, or that now
    qualify); new venues join the tour, ones already on it or taken off it are left alone."""
    _get(tour_id)
    stop = _get_stop(tour_id, stop_id)
    search_stop(stop, g.user["id"])
    flash(f"Searching {stop['radius_miles']:g} miles around {stop['place']} again. New venues will join the tour.",
          "success")
    return redirect(url_for("tours.detail", tour_id=tour_id))


@bp.route("/<int:tour_id>/stops/<int:stop_id>/wider", methods=["POST"])
@login_required
def search_wider(tour_id, stop_id):
    """Look further out around a stop; new venues join the tour (removed ones stay off)."""
    _get(tour_id)
    stop = _get_stop(tour_id, stop_id)
    max_radius = current_app.config["MAX_RADIUS_MILES"]
    try:
        radius = float(request.form.get("radius") or 0)
    except ValueError:
        radius = 0
    if radius <= stop["radius_miles"]:
        radius = stop["radius_miles"] + 5
    radius = min(radius, max_radius)
    if radius <= stop["radius_miles"]:
        flash(f"{stop['place']} is already searched as far out as allowed ({max_radius:g} miles).", "error")
        return redirect(url_for("tours.detail", tour_id=tour_id))
    search_stop(stop, g.user["id"], radius_miles=radius)
    flash(f"Searching {radius:g} miles around {stop['place']}. New venues will join the tour.", "success")
    return redirect(url_for("tours.detail", tour_id=tour_id))


@bp.route("/<int:tour_id>/stops/<int:stop_id>/retry", methods=["POST"])
@login_required
def retry_stop(tour_id, stop_id):
    _get(tour_id)
    stop = _get_stop(tour_id, stop_id)
    search_stop(stop, g.user["id"])
    flash(f"Searching around {stop['place']} again.", "success")
    return redirect(url_for("tours.detail", tour_id=tour_id))


@bp.route("/<int:tour_id>/stops/<int:stop_id>/delete", methods=["POST"])
@login_required
def delete_stop(tour_id, stop_id):
    tour = _get(tour_id)
    stop = _get_stop(tour_id, stop_id)
    lead_ids = [r["lead_id"] for r in query("SELECT lead_id FROM lead_tours WHERE stop_id = ?", (stop_id,))]
    if request.form.get("remove_venues") == "1":
        # Venues with a gig or a conversation stay; the rest come off the tour (they stay in Venues).
        keep = {r["id"] for r in query(
            f"SELECT id FROM leads WHERE id IN ({','.join('?' * len(lead_ids))}) AND (status != 'new' "
            f"OR last_contacted_at IS NOT NULL)", lead_ids)} if lead_ids else set()
        drop = [i for i in lead_ids if i not in keep]
        if drop:
            execute(f"DELETE FROM lead_tours WHERE stop_id = ? AND lead_id IN ({','.join('?' * len(drop))})",
                    (stop_id, *drop))
    execute("DELETE FROM tour_stops WHERE id = ?", (stop_id,))
    activity.log(None, "tour_deleted", f"Removed the stop {stop['place']} from “{tour['name']}”")
    flash(f"Removed the stop {stop['place']}.", "success")
    return redirect(url_for("tours.detail", tour_id=tour_id))


SHOW_FILTERS = {
    "all": "All",
    "high": "💎 High-end",
    "email": "Have an email",
    "call": "Phone or form only",
    "nothing": "No contact info",
    "contacted": "Contacted",
    "booked": "Booked",
}


@bp.route("/<int:tour_id>/venues")
@login_required
def venues(tour_id):
    tour = _get(tour_id)
    all_venues = _tour_venues(tour_id)
    show = request.args.get("show") if request.args.get("show") in SHOW_FILTERS else "all"
    stop_filter = request.args.get("stop", type=int)
    category = request.args.get("category") or ""

    def keep(l):
        if stop_filter and l["stop_id"] != stop_filter:
            return False
        if category and l["category"] != category:
            return False
        if show == "high":
            return l["tier"] == "high"
        if show == "email":
            return _usable_email(l)
        if show == "call":
            return not _usable_email(l) and bool(l["phone"] or l["contact_form_url"])
        if show == "nothing":
            return not _usable_email(l) and not l["phone"] and not l["contact_form_url"]
        if show == "contacted":
            return l["status"] != "new" or bool(l["last_contacted_at"])
        if show == "booked":
            return l["status"] == "booked"
        return True

    shown = [l for l in all_venues if keep(l)]
    stops = tour_stops(tour_id)
    by_stop = []
    for s in stops:
        rows = [l for l in shown if l["stop_id"] == s["id"]]
        if rows:
            by_stop.append((s, rows))
    loose = [l for l in shown if not l["stop_id"] or l["stop_id"] not in {s["id"] for s in stops}]
    if loose:
        by_stop.append((None, loose))
    categories = sorted({l["category"] for l in all_venues})
    return _tour_page(tour, "venues", venues=all_venues, by_stop=by_stop, shown=len(shown), show=show,
                      show_filters=SHOW_FILTERS, stops=stops, stop_filter=stop_filter, category=category,
                      venue_categories=categories, excluded=excluded_leads(tour_id), users=active_users())


@bp.route("/<int:tour_id>/venues/<int:lead_id>/remove", methods=["POST"])
@login_required
def remove_venue(tour_id, lead_id):
    tour = _get(tour_id)
    remove_leads([lead_id], tour_id, user_id=g.user["id"])
    name = (query("SELECT name FROM leads WHERE id = ?", (lead_id,), one=True) or {"name": "Venue"})["name"]
    flash(f"Took {name} off “{tour['name']}”. It won't come back when you search wider.", "success")
    return redirect(_back(url_for("tours.venues", tour_id=tour_id)))


@bp.route("/<int:tour_id>/venues/<int:lead_id>/restore", methods=["POST"])
@login_required
def restore_venue(tour_id, lead_id):
    _get(tour_id)
    stop = query("SELECT s.id FROM search_results r JOIN searches se ON se.id = r.search_id "
                 "JOIN tour_stops s ON s.id = se.stop_id WHERE r.lead_id = ? AND s.tour_id = ? LIMIT 1",
                 (lead_id, tour_id), one=True)
    add_leads([lead_id], tour_id, user_id=g.user["id"], stop_id=stop["id"] if stop else None)
    flash("Put it back on the tour.", "success")
    return redirect(_back(url_for("tours.venues", tour_id=tour_id)))


def _back(default):
    back = request.form.get("back") or ""
    return back if back.startswith("/") and not back.startswith("//") else default


@bp.route("/<int:tour_id>/reach-out")
@login_required
def outreach(tour_id):
    tour = _get(tour_id)
    venues_ = _tour_venues(tour_id)
    # Venue type: email one kind of venue at a time, each with the email written for it.
    category = request.args.get("type") or ""
    ready = outreach_buckets(venues_)["ready"]
    types = sorted({l["category"] for l in venues_}, key=lambda c: category_label(c))
    type_counts = [(c, sum(1 for l in ready if l["category"] == c)) for c in types]
    if category not in types:
        category = ""
    campaigns = query("SELECT id, name, category FROM campaigns WHERE active = 1 ORDER BY name COLLATE NOCASE")
    if category:   # the emails meant for this type first, then general ones, then the rest
        campaigns = sorted(campaigns, key=lambda c: (c["category"] != category, bool(c["category"])))
    meant_for = [c for c in campaigns if category and c["category"] == category]
    return _tour_page(tour, "outreach", venues=venues_, campaigns=campaigns, category=category,
                      type_counts=type_counts, ready_total=len(ready), has_matching_email=bool(meant_for),
                      shown_venues=[l for l in venues_ if l["category"] == category] if category else None)


@bp.route("/<int:tour_id>/schedule")
@login_required
def schedule(tour_id):
    tour = _get(tour_id)
    venues_ = _tour_venues(tour_id)
    gigs = tour_gigs(tour_id)
    talking = [l for l in venues_ if l["status"] in ("replied", "negotiating", "booked")]
    return _tour_page(tour, "schedule", venues=venues_, gigs=gigs, stops=tour_stops(tour_id),
                      bookable=talking or venues_, today=local_today())


@bp.route("/<int:tour_id>/gigs", methods=["POST"])
@login_required
def new_gig(tour_id):
    _get(tour_id)
    lead_id = request.form.get("lead_id", type=int)
    gig_date = _clean_date(request.form.get("gig_date"))
    if not lead_id or not gig_date:
        flash("Pick the venue and the date of the gig.", "error")
        return redirect(_back(url_for("tours.schedule", tour_id=tour_id)))
    add_leads([lead_id], tour_id, user_id=g.user["id"])
    add_gig(lead_id, gig_date, _clean_time(request.form.get("start_time")), _clean_time(request.form.get("end_time")),
            request.form.get("notes", "").strip(), tour_id=tour_id, user_id=g.user["id"])
    flash("Gig added to the schedule. 🎶", "success")
    return redirect(_back(url_for("tours.schedule", tour_id=tour_id)))


def _clean_time(value):
    value = (value or "").strip()
    return value if len(value) == 5 and value[2] == ":" and value.replace(":", "").isdigit() else None


@bp.route("/<int:tour_id>/schedule.ics")
@login_required
def calendar(tour_id):
    tour = _get(tour_id)
    from ..gigs import ics_calendar

    body = ics_calendar(tour_gigs(tour_id), f"{get_setting('group_name') or 'Gigs'}: {tour['name']}")
    return Response(body, mimetype="text/calendar",
                    headers={"Content-Disposition": f'attachment; filename="tour-{tour_id}.ics"'})
