"""Tours: named trips (e.g. "Spring 2027 — New England") that group leads.

A lead can be on several tours. A map search can belong to a tour; leads
added from that search join the tour automatically.
"""
from . import activity
from .db import get_db, now_iso, query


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


def add_leads(lead_ids, tour_id, user_id=activity._UNSET):
    """Put leads on a tour. Returns how many weren't on it already."""
    tour = get_tour(tour_id)
    if tour is None or not lead_ids:
        return 0
    conn = get_db()
    added = 0
    for lead_id in dict.fromkeys(lead_ids):
        cur = conn.execute("INSERT OR IGNORE INTO lead_tours (lead_id, tour_id, added_at) VALUES (?, ?, ?)",
                           (lead_id, tour_id, now_iso()))
        if cur.rowcount:
            added += 1
            activity.log(lead_id, "tour_added", f"Added to tour “{tour['name']}”", user_id=user_id, commit=False)
    conn.commit()
    return added


def remove_leads(lead_ids, tour_id, user_id=activity._UNSET):
    """Take leads off a tour (the leads themselves are kept). Returns how many were removed."""
    tour = get_tour(tour_id)
    if tour is None or not lead_ids:
        return 0
    conn = get_db()
    removed = 0
    for lead_id in dict.fromkeys(lead_ids):
        cur = conn.execute("DELETE FROM lead_tours WHERE lead_id = ? AND tour_id = ?", (lead_id, tour_id))
        if cur.rowcount:
            removed += 1
            activity.log(lead_id, "tour_removed", f"Removed from tour “{tour['name']}”", user_id=user_id, commit=False)
    conn.commit()
    return removed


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
