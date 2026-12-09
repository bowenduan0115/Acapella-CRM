"""Tours: named trips (e.g. "Spring 2027 — New England") that group leads.

A lead can be on several tours. A map search can belong to a tour; leads
added from that search join the tour automatically.
"""
import json

from . import activity
from .db import execute, get_db, now_iso, query


def get_tour(tour_id):
    return query("SELECT * FROM tours WHERE id = ?", (tour_id,), one=True) if tour_id else None


def all_tours(include_archived=False):
    """Tours for menus: upcoming/current first (by start date), then undated, then archived."""
    where = "" if include_archived else "WHERE archived = 0"
    return query(f"SELECT * FROM tours {where} "
                 "ORDER BY archived, start_date IS NULL, start_date DESC, name COLLATE NOCASE")


def parse_tour_id(value):
    """A tour id from a form/query value, or None (also None for unknown tours)."""
    value = str(value or "").strip()
    if not value.isdigit():
        return None
    return int(value) if get_tour(int(value)) else None


def add_leads(lead_ids, tour_id, user_id=activity._UNSET, stop_id=None, automatic=False):
    """Put leads on a tour (at a stop, if given). Returns how many weren't on it already.

    Adding a venue by hand undoes an earlier removal. Automatic adds (a stop's search)
    leave out venues someone took off this tour."""
    tour = get_tour(tour_id)
    if tour is None or not lead_ids:
        return 0
    conn = get_db()
    excluded = set() if not automatic else {
        r["lead_id"] for r in conn.execute("SELECT lead_id FROM tour_exclusions WHERE tour_id = ?", (tour_id,))}
    added = 0
    for lead_id in dict.fromkeys(lead_ids):
        if lead_id in excluded:
            continue
        if not automatic:
            conn.execute("DELETE FROM tour_exclusions WHERE tour_id = ? AND lead_id = ?", (tour_id, lead_id))
        cur = conn.execute("INSERT OR IGNORE INTO lead_tours (lead_id, tour_id, added_at, stop_id) VALUES (?, ?, ?, ?)",
                           (lead_id, tour_id, now_iso(), stop_id))
        if cur.rowcount:
            added += 1
            if not automatic:  # a stop's search adds dozens at once; its own log line covers them
                activity.log(lead_id, "tour_added", f"Added to tour “{tour['name']}”", user_id=user_id, commit=False)
        elif stop_id:
            conn.execute("UPDATE lead_tours SET stop_id = ? WHERE lead_id = ? AND tour_id = ? AND stop_id IS NULL",
                         (stop_id, lead_id, tour_id))
    conn.commit()
    return added


def remove_leads(lead_ids, tour_id, user_id=activity._UNSET):
    """Take leads off a tour (the leads themselves are kept). Returns how many were removed.
    The tour remembers, so searching wider around a stop doesn't bring them back."""
    tour = get_tour(tour_id)
    if tour is None or not lead_ids:
        return 0
    conn = get_db()
    removed = 0
    for lead_id in dict.fromkeys(lead_ids):
        cur = conn.execute("DELETE FROM lead_tours WHERE lead_id = ? AND tour_id = ?", (lead_id, tour_id))
        conn.execute("INSERT OR IGNORE INTO tour_exclusions (tour_id, lead_id, removed_at) VALUES (?, ?, ?)",
                     (tour_id, lead_id, now_iso()))
        if cur.rowcount:
            removed += 1
            activity.log(lead_id, "tour_removed", f"Removed from tour “{tour['name']}”", user_id=user_id, commit=False)
    conn.commit()
    return removed


# ---------------------------------------------------------------- stops


def get_stop(stop_id):
    return query("SELECT * FROM tour_stops WHERE id = ?", (stop_id,), one=True) if stop_id else None


def tour_stops(tour_id):
    """A tour's stops in date order, each with its venue counts and latest search."""
    return query(
        "SELECT s.*, "
        "(SELECT COUNT(*) FROM lead_tours lt WHERE lt.stop_id = s.id) AS venues, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.stop_id = s.id "
        "   AND l.email IS NOT NULL AND l.email != '') AS with_email, "
        "(SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.stop_id = s.id "
        "   AND l.status = 'booked') AS booked, "
        "(SELECT COUNT(*) FROM gigs gg WHERE gg.stop_id = s.id) AS gigs, "
        "(SELECT id FROM searches se WHERE se.stop_id = s.id ORDER BY se.id DESC LIMIT 1) AS search_id, "
        "(SELECT status FROM searches se WHERE se.stop_id = s.id ORDER BY se.id DESC LIMIT 1) AS search_status, "
        "(SELECT error FROM searches se WHERE se.stop_id = s.id ORDER BY se.id DESC LIMIT 1) AS search_error, "
        "(SELECT emails_total FROM searches se WHERE se.stop_id = s.id ORDER BY se.id DESC LIMIT 1) AS emails_total, "
        "(SELECT emails_checked FROM searches se WHERE se.stop_id = s.id ORDER BY se.id DESC LIMIT 1) AS emails_checked "
        "FROM tour_stops s WHERE s.tour_id = ? "
        "ORDER BY s.start_date IS NULL, s.start_date, s.id", (tour_id,))


def create_stop(tour_id, place, start_date, end_date, radius_miles, categories, notes=None, high_end=False):
    return execute(
        "INSERT INTO tour_stops (tour_id, place, start_date, end_date, radius_miles, categories, notes, created_at, "
        "high_end) VALUES (?,?,?,?,?,?,?,?,?)",
        (tour_id, place, start_date, end_date, radius_miles, json.dumps(categories), notes, now_iso(),
         1 if high_end else 0))


def search_stop(stop, user_id, radius_miles=None, categories=None):
    """Search around a stop (wider than before, if a radius is given; only some venue types, if
    given). Runs in the background; every venue it finds joins the tour at this stop, and venues
    already on the tour or taken off it are left as they are. Returns the search id."""
    from .jobs import submit
    from .sourcing import create_search, run_search

    radius = radius_miles or stop["radius_miles"]
    if radius != stop["radius_miles"]:
        execute("UPDATE tour_stops SET radius_miles = ? WHERE id = ?", (radius, stop["id"]))
    search_id = create_search(stop["place"], radius, categories or json.loads(stop["categories"] or "[]"), user_id,
                              tour_id=stop["tour_id"], stop_id=stop["id"], high_end=bool(stop["high_end"]))
    submit(run_search, search_id)
    return search_id


def add_search_venues(search_id):
    """A stop's search found places: make them venues (leads) and put them on the tour.
    Places skipped as unlikely venues, and ones taken off this tour before, stay off."""
    from .sourcing import import_results

    search = query("SELECT * FROM searches WHERE id = ?", (search_id,), one=True)
    if search is None or not search["stop_id"] or not search["tour_id"]:
        return 0
    # High-end-only stops take just the venues that look high-end (more qualify once their
    # websites are read: see sourcing._add_high_end).
    only = " AND tier = 'high'" if search["high_end"] else ""
    ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ? AND skip_reason IS NULL "
                                  f"AND lead_id IS NULL{only}", (search_id,))]
    import_results(search_id, ids, user_id=search["created_by"], owner_id=None, log=False)
    lead_ids = [r["lead_id"] for r in query("SELECT lead_id FROM search_results WHERE search_id = ? "
                                            f"AND skip_reason IS NULL AND lead_id IS NOT NULL{only} ORDER BY distance_miles",
                                            (search_id,))]
    added = add_leads(lead_ids, search["tour_id"], user_id=search["created_by"], stop_id=search["stop_id"],
                      automatic=True)
    tour = get_tour(search["tour_id"])
    if added:
        activity.log(None, "tour_added",
                     f"{added} venue{'s' if added != 1 else ''} within {search['radius_miles']:g} mi of "
                     f"{search['location_query']} joined “{tour['name']}”", user_id=search["created_by"])
    return added


def excluded_leads(tour_id):
    return query("SELECT l.id, l.name, l.city, e.removed_at FROM tour_exclusions e JOIN leads l ON l.id = e.lead_id "
                 "WHERE e.tour_id = ? ORDER BY e.removed_at DESC", (tour_id,))


# ---------------------------------------------------------------- gigs


def tour_gigs(tour_id):
    return query(
        "SELECT gg.*, l.name AS venue, l.address, l.city, l.state, l.contact_name, l.phone, l.email, "
        "s.place AS stop_place FROM gigs gg JOIN leads l ON l.id = gg.lead_id "
        "LEFT JOIN tour_stops s ON s.id = gg.stop_id WHERE gg.tour_id = ? "
        "ORDER BY gg.gig_date, gg.start_time IS NULL, gg.start_time", (tour_id,))


def add_gig(lead_id, gig_date, start_time=None, end_time=None, notes=None, tour_id=None, user_id=None):
    """Book a performance: saves the date and marks the venue booked."""
    stop = None
    if tour_id:
        on = query("SELECT stop_id FROM lead_tours WHERE lead_id = ? AND tour_id = ?", (lead_id, tour_id), one=True)
        stop = on["stop_id"] if on else None
    gig_id = execute(
        "INSERT INTO gigs (lead_id, tour_id, stop_id, gig_date, start_time, end_time, notes, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (lead_id, tour_id, stop, gig_date, start_time or None, end_time or None, notes or None, user_id, now_iso()))
    when = gig_date + (f" at {start_time}" if start_time else "")
    activity.log(lead_id, "gig_booked", f"Gig booked for {when}", user_id=user_id)
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    if lead and lead["status"] != "booked":
        from .routes.leads import change_status

        change_status(lead, "booked")
    return gig_id


def tours_by_lead(lead_ids):
    """{lead_id: [tour rows]} for showing tour tags next to leads."""
    if not lead_ids:
        return {}
    rows = query(
        f"SELECT lt.lead_id, t.* FROM lead_tours lt JOIN tours t ON t.id = lt.tour_id "
        f"WHERE lt.lead_id IN ({','.join('?' * len(lead_ids))}) ORDER BY t.start_date IS NULL, t.start_date, t.name",
        list(lead_ids))
    out = {}
    for r in rows:
        out.setdefault(r["lead_id"], []).append(r)
    return out


def tour_names(lead_id):
    return [r["name"] for r in query(
        "SELECT t.name FROM lead_tours lt JOIN tours t ON t.id = lt.tour_id WHERE lt.lead_id = ? ORDER BY t.name",
        (lead_id,))]


def leads_by_location(mode, place="", miles=10, search_id=None, city="", state="", only_untoured=False):
    """Leads matching a location, for adding to a tour in one go.

    mode "near":   within `miles` of `place` (any address/city/ZIP; uses map coordinates, so it
                   also catches leads whose city is missing from the map data)
    mode "search": everything that came from one of your map searches
    mode "place":  by city and/or state as written on the lead
    Returns (leads, info) where info has the geocoded center or a count of leads that can't be placed.
    """
    from .constants import state_code
    from .sourcing import geocode, haversine_miles

    info = {}
    where = ["1=1"]
    params = []
    if only_untoured:
        where.append("NOT EXISTS (SELECT 1 FROM lead_tours lt WHERE lt.lead_id = l.id)")
    base = "SELECT l.* FROM leads l WHERE "
    if mode == "near":
        lat, lon, display = geocode(place)
        info["center"] = display
        rows = query(base + " AND ".join(where + ["l.lat IS NOT NULL"]), params)
        hits = []
        for r in rows:
            d = haversine_miles(lat, lon, r["lat"], r["lon"])
            if d <= miles:
                hits.append((d, r))
        hits.sort(key=lambda pair: pair[0])
        info["distances"] = {r["id"]: round(d, 1) for d, r in hits}
        info["unplaced"] = query("SELECT COUNT(*) AS n FROM leads WHERE lat IS NULL", one=True)["n"]
        return [r for _, r in hits], info
    if mode == "search":
        where.append("(l.search_id = ? OR l.id IN (SELECT lead_id FROM search_results WHERE search_id = ? AND lead_id IS NOT NULL))")
        params += [search_id, search_id]
        return query(base + " AND ".join(where) + " ORDER BY l.name COLLATE NOCASE", params), info
    # mode == "place"
    if city.strip():
        where.append("LOWER(TRIM(l.city)) = LOWER(?)")
        params.append(city.strip())
    if state.strip():
        code = state_code(state)
        from .constants import US_STATES
        where.append("(UPPER(TRIM(l.state)) = ? OR LOWER(TRIM(l.state)) = LOWER(?))")
        params += [code, US_STATES.get(code, state.strip())]
    missing = []
    if city.strip():
        missing.append("l.city IS NULL OR l.city = ''")
    if state.strip():
        missing.append("l.state IS NULL OR l.state = ''")
    if missing:
        info["unplaced"] = query(f"SELECT COUNT(*) AS n FROM leads l WHERE {' OR '.join(missing)}", one=True)["n"]
    return query(base + " AND ".join(where) + " ORDER BY l.city, l.name COLLATE NOCASE", params), info
