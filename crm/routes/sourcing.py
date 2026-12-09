"""Find leads: search the map near a location and add results to the pipeline."""
import json

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from ..auth import active_users, login_required
from ..db import query, scalar
from ..enrich import enrich_many
from ..jobs import submit
from ..settings_store import get_setting
from ..sourcing import SEARCHABLE_CATEGORIES, create_search, import_results, run_search, wants_high_end
from ..tours import add_leads, all_tours, get_tour, parse_tour_id

bp = Blueprint("sourcing", __name__, url_prefix="/find")


@bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    if request.method == "POST":
        location = request.form.get("location", "").strip()
        categories = [c for c in request.form.getlist("categories") if c in SEARCHABLE_CATEGORIES]
        try:
            radius = float(request.form.get("radius", 10))
        except ValueError:
            radius = 10
        max_radius = current_app.config["MAX_RADIUS_MILES"]
        if not location:
            flash("Enter a city, address or ZIP code to search around.", "error")
        elif not categories:
            flash("Pick at least one type of venue.", "error")
        elif not 0.5 <= radius <= max_radius:
            flash(f"Radius must be between 0.5 and {max_radius} miles.", "error")
        else:
            search_id = create_search(location, radius, categories, g.user["id"], parse_tour_id(request.form.get("tour_id")),
                                      high_end=wants_high_end(request.form))
            submit(run_search, search_id)
            return redirect(url_for("sourcing.results", search_id=search_id))
    searches = query(
        "SELECT s.*, u.name AS user_name, t.name AS tour_name, "
        "(SELECT COUNT(*) FROM search_results r WHERE r.search_id = s.id AND r.lead_id IS NOT NULL) AS added "
        "FROM searches s LEFT JOIN users u ON u.id = s.created_by LEFT JOIN tours t ON t.id = s.tour_id "
        "ORDER BY s.created_at DESC LIMIT 50"
    )
    return render_template(
        "sourcing/index.html", categories=SEARCHABLE_CATEGORIES, searches=searches,
        tours=all_tours(), chosen_tour=request.form.get("tour_id") or request.args.get("tour") or "",
        home_base=get_setting("home_base") or "", max_radius=current_app.config["MAX_RADIUS_MILES"],
    )


@bp.route("/<int:search_id>")
@login_required
def results(search_id):
    search = query("SELECT s.*, u.name AS user_name FROM searches s LEFT JOIN users u ON u.id = s.created_by WHERE s.id = ?",
                   (search_id,), one=True)
    if search is None:
        abort(404)
    category = request.args.get("category") or ""
    show = request.args.get("show") or ("high" if search["high_end"] else "all")
    show_skipped = show == "skipped"
    sql = "SELECT * FROM search_results WHERE search_id = ? AND skip_reason IS " + ("NOT NULL" if show_skipped else "NULL")
    args = [search_id]
    if category:
        sql += " AND category = ?"
        args.append(category)
    if show == "new":
        sql += " AND lead_id IS NULL"
    elif show == "high":
        sql += " AND tier = 'high'"
    elif show == "email":
        sql += " AND ((email IS NOT NULL AND email != '') OR (email_candidates IS NOT NULL AND email_candidates != '[]'))"
    rows = query(sql + " ORDER BY distance_miles", args)
    counts = {r["category"]: r["n"] for r in query(
        "SELECT category, COUNT(*) AS n FROM search_results WHERE search_id = ? AND skip_reason IS NULL GROUP BY category",
        (search_id,))}
    skipped = query("SELECT skip_reason, COUNT(*) AS n FROM search_results WHERE search_id = ? AND skip_reason IS NOT NULL "
                    "GROUP BY skip_reason ORDER BY n DESC", (search_id,))
    stats = query(
        "SELECT COUNT(*) AS total, SUM(lead_id IS NOT NULL) AS added, SUM(website IS NOT NULL) AS with_site, "
        "SUM(email IS NOT NULL OR (email_candidates IS NOT NULL AND email_candidates != '[]')) AS with_email, "
        "SUM(email_candidates LIKE '%\"match\": \"best\"%') AS best_matches, SUM(tier = 'high') AS high_end "
        "FROM search_results WHERE search_id = ? AND skip_reason IS NULL", (search_id,), one=True)
    return render_template(
        "sourcing/results.html", search=search, results=rows, counts=counts, stats=stats,
        searched_categories=json.loads(search["categories"]), category=category, show=show,
        users=active_users(), tours=all_tours(), search_tour=get_tour(search["tour_id"]),
        skipped=skipped, skipped_total=sum(r["n"] for r in skipped),
        max_radius=current_app.config["MAX_RADIUS_MILES"],
    )


@bp.route("/<int:search_id>/wider", methods=["POST"])
@login_required
def wider(search_id):
    """The same search, further out. Places already in the CRM show as added; new ones can be added."""
    search = query("SELECT * FROM searches WHERE id = ?", (search_id,), one=True)
    if search is None:
        abort(404)
    if search["stop_id"]:  # a tour stop: widen the stop so new venues join the tour
        from ..tours import get_stop, search_stop

        stop = get_stop(search["stop_id"])
        if stop is not None:
            radius = min(max(request.form.get("radius", type=float) or 0, stop["radius_miles"] + 5),
                         current_app.config["MAX_RADIUS_MILES"])
            new_id = search_stop(stop, g.user["id"], radius_miles=radius)
            return redirect(url_for("sourcing.results", search_id=new_id))
    max_radius = current_app.config["MAX_RADIUS_MILES"]
    radius = request.form.get("radius", type=float) or 0
    if radius <= search["radius_miles"]:
        radius = search["radius_miles"] + 5
    radius = min(radius, max_radius)
    if radius <= search["radius_miles"]:
        flash(f"That's already as far as a search goes ({max_radius:g} miles).", "error")
        return redirect(url_for("sourcing.results", search_id=search_id))
    new_id = create_search(search["location_query"], radius, json.loads(search["categories"]), g.user["id"],
                           search["tour_id"], high_end=bool(search["high_end"]))
    submit(run_search, new_id)
    flash(f"Searching {radius:g} miles around {search['location_query']}. Places you already have are marked "
          "“in CRM”; choose “Not in the CRM yet” to see just what's new.", "success")
    return redirect(url_for("sourcing.results", search_id=new_id))


@bp.route("/<int:search_id>/progress")
@login_required
def progress(search_id):
    search = query("SELECT status, emails_total, emails_checked FROM searches WHERE id = ?", (search_id,), one=True)
    if search is None:
        abort(404)
    return jsonify(status=search["status"], total=search["emails_total"], checked=search["emails_checked"])


@bp.route("/<int:search_id>/import", methods=["POST"])
@login_required
def import_selected(search_id):
    if request.form.get("all_new"):
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ? AND lead_id IS NULL "
                                      "AND skip_reason IS NULL", (search_id,))]
    else:
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    owner = request.form.get("owner_id")
    owner_id = g.user["id"] if owner == "me" else (int(owner) if owner and owner.isdigit() else None)
    created = import_results(search_id, ids, g.user["id"], owner_id)
    tour = get_tour(parse_tour_id(request.form.get("tour_id")))
    if tour and ids:
        # Everything selected joins the tour, including places that were already in the CRM.
        lead_ids = [r["lead_id"] for r in query(
            f"SELECT lead_id FROM search_results WHERE search_id = ? AND lead_id IS NOT NULL AND id IN ({','.join('?' * len(ids))})",
            (search_id, *ids))]
        on_tour = add_leads(lead_ids, tour["id"], user_id=g.user["id"])
        if not created:
            flash(f"Added {on_tour} lead{'s' if on_tour != 1 else ''} already in the CRM to “{tour['name']}”."
                  if on_tour else f"Those places are already on “{tour['name']}”.", "success" if on_tour else "error")
            return redirect(url_for("leads.index", tour=tour["id"]))
    if not created:
        flash("Nothing new to add. Select places that aren't already in the CRM.", "error")
        return redirect(url_for("sourcing.results", search_id=search_id))
    # Searches from before email lookup was built in (or not finished yet) get looked up now.
    needs = [r["lead_id"] for r in query(
        f"SELECT lead_id FROM search_results WHERE search_id = ? AND lookup_status IS NULL "
        f"AND lead_id IN ({','.join('?' * len(created))})", (search_id, *created))]
    if needs:
        submit(enrich_many, needs, user_id=g.user["id"])
    pending = scalar(f"SELECT COUNT(*) FROM search_results WHERE search_id = ? AND lookup_status IN ('pending', 'deep') "
                     f"AND lead_id IN ({','.join('?' * len(created))})", (search_id, *created))
    flash(f"Added {len(created)} lead{'s' if len(created) != 1 else ''} to "
          + (f"the tour “{tour['name']}”" if tour else "the pipeline")
          + (" and started looking for their emails (takes a few minutes)." if needs else
             f". Emails for {pending} of them are still being looked up and will appear on their own." if pending else "."),
          "success")
    if tour:
        return redirect(url_for("leads.index", tour=tour["id"], search_id=search_id, sort="name"))
    return redirect(url_for("leads.index", search_id=search_id, sort="name"))
