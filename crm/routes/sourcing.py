"""Find leads: search the map near a location and add results to the pipeline."""
import json

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from ..auth import active_users, login_required
from ..db import query
from ..enrich import enrich_many
from ..jobs import submit
from ..settings_store import get_setting
from ..sourcing import SEARCHABLE_CATEGORIES, create_search, import_results, run_search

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
            search_id = create_search(location, radius, categories, g.user["id"])
            submit(run_search, search_id)
            return redirect(url_for("sourcing.results", search_id=search_id))
    searches = query(
        "SELECT s.*, u.name AS user_name, (SELECT COUNT(*) FROM search_results r WHERE r.search_id = s.id AND r.lead_id IS NOT NULL) AS added "
        "FROM searches s LEFT JOIN users u ON u.id = s.created_by ORDER BY s.created_at DESC LIMIT 50"
    )
    return render_template(
        "sourcing/index.html", categories=SEARCHABLE_CATEGORIES, searches=searches,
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
    show = request.args.get("show") or "all"
    sql = "SELECT * FROM search_results WHERE search_id = ?"
    args = [search_id]
    if category:
        sql += " AND category = ?"
        args.append(category)
    if show == "new":
        sql += " AND lead_id IS NULL"
    rows = query(sql + " ORDER BY distance_miles", args)
    counts = {r["category"]: r["n"] for r in query(
        "SELECT category, COUNT(*) AS n FROM search_results WHERE search_id = ? GROUP BY category", (search_id,))}
    stats = query(
        "SELECT COUNT(*) AS total, SUM(lead_id IS NOT NULL) AS added, SUM(website IS NOT NULL) AS with_site, "
        "SUM(email IS NOT NULL) AS with_email FROM search_results WHERE search_id = ?", (search_id,), one=True)
    return render_template(
        "sourcing/results.html", search=search, results=rows, counts=counts, stats=stats,
        searched_categories=json.loads(search["categories"]), category=category, show=show,
        users=active_users(),
    )


@bp.route("/<int:search_id>/import", methods=["POST"])
@login_required
def import_selected(search_id):
    if request.form.get("all_new"):
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ? AND lead_id IS NULL", (search_id,))]
    else:
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    owner = request.form.get("owner_id")
    owner_id = g.user["id"] if owner == "me" else (int(owner) if owner and owner.isdigit() else None)
    created = import_results(search_id, ids, g.user["id"], owner_id)
    if not created:
        flash("Nothing new to add. Select places that aren't already in the CRM.", "error")
        return redirect(url_for("sourcing.results", search_id=search_id))
    if request.form.get("find_emails"):
        needs = [r["id"] for r in query(
            f"SELECT id FROM leads WHERE id IN ({','.join('?' * len(created))}) AND (email IS NULL OR email = '')", created)]
        if needs:
            submit(enrich_many, needs, user_id=g.user["id"])
    flash(f"Added {len(created)} lead{'s' if len(created) != 1 else ''} to the pipeline"
          + (" and started looking for their emails (takes a few minutes)." if request.form.get("find_emails") else "."), "success")
    return redirect(url_for("leads.index", search_id=search_id, sort="name"))
