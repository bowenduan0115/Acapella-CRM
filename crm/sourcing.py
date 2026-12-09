"""Find potential venues near a location using free OpenStreetMap data.

1. Nominatim turns "New Haven, CT" into latitude/longitude.
2. Overpass returns every named place matching the chosen categories within
   the radius.
3. Results are saved to `search_results`; members then pick which ones to add
   to the pipeline as leads.

To make a new kind of place searchable, add an entry to `SEARCH_FILTERS`
(and a label in `constants.LEAD_CATEGORIES`). Filters use OpenStreetMap tags —
browse https://wiki.openstreetmap.org/wiki/Map_features to find them.
"""
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from flask import current_app

from . import activity
from .constants import LEAD_CATEGORIES
from . import venue_tiers
from .venue_rules import skip_reason
from .db import execute, get_db, now_iso, query

# category key -> list of (tag, operator, value). "=" is exact, "~" is a regex.
SEARCH_FILTERS = {
    "school": [("amenity", "=", "school")],
    "college": [("amenity", "~", "^(college|university)$")],
    "library": [("amenity", "=", "library")],
    "senior_living": [
        ("amenity", "=", "nursing_home"),
        ("social_facility", "~", "^(nursing_home|assisted_living)$"),
        ("social_facility:for", "=", "senior"),
        ("community_centre:for", "~", "senior"),
    ],
    "restaurant": [("amenity", "=", "restaurant")],
    "cafe": [("amenity", "=", "cafe")],
    "bar": [("amenity", "~", "^(bar|pub)$")],
    "community_center": [("amenity", "~", "^(community_centre|social_centre)$")],
    "worship": [("amenity", "=", "place_of_worship")],
    "arts_venue": [("amenity", "~", "^(theatre|arts_centre)$"), ("tourism", "=", "museum")],
    "hospital": [("amenity", "=", "hospital")],
    "event_venue": [("amenity", "~", "^(events_venue|conference_centre)$"), ("tourism", "=", "hotel")],
}

SEARCHABLE_CATEGORIES = {key: LEAD_CATEGORIES[key] for key in SEARCH_FILTERS}
METERS_PER_MILE = 1609.344


class SourcingError(Exception):
    pass


def _user_agent():
    contact = current_app.config.get("OSM_CONTACT_EMAIL")
    if contact:
        return f"AcappellaCRM/1.0 (lead sourcing; contact: {contact})"
    return "AcappellaCRM/1.0 (lead sourcing)"


def geocode(location):
    """Return (lat, lon, display_name) for a US place name or address."""
    try:
        resp = requests.get(
            current_app.config["NOMINATIM_URL"],
            params={"q": location, "format": "jsonv2", "limit": 1, "countrycodes": "us"},
            headers={"User-Agent": _user_agent()},
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise SourcingError(f"Couldn't reach the location service: {exc}") from exc
    if not data:
        raise SourcingError(f"Couldn't find “{location}”. Try a city and state, e.g. “New Haven, CT”.")
    top = data[0]
    return float(top["lat"]), float(top["lon"]), top.get("display_name", location)


def build_overpass_query(lat, lon, radius_miles, categories):
    radius_m = int(radius_miles * METERS_PER_MILE)
    parts = []
    for key in categories:
        for tag, op, value in SEARCH_FILTERS[key]:
            parts.append(f'nwr["{tag}"{op}"{value}"]["name"](around:{radius_m},{lat:.6f},{lon:.6f});')
    return f"[out:json][timeout:180];({''.join(parts)});out center tags;"


class _ServerBusy(Exception):
    """One map server couldn't answer this time (busy, down, or returned an error page)."""

    def __init__(self, reason, too_big=False):
        super().__init__(reason)
        self.too_big = too_big


def _ask_overpass(url, query_text):
    try:
        resp = requests.post(url, data={"data": query_text}, headers={"User-Agent": _user_agent()}, timeout=240)
    except requests.RequestException as exc:
        raise _ServerBusy(f"couldn't connect ({exc.__class__.__name__})") from exc
    if resp.status_code in (429, 502, 503, 504):
        raise _ServerBusy(f"busy ({resp.status_code})")
    if resp.status_code != 200:
        raise _ServerBusy(f"error {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:   # some mirrors answer 200 with an HTML error page when their database is down
        raise _ServerBusy("returned an error page") from exc
    remark = data.get("remark") or ""
    if "runtime error" in remark:   # e.g. the query ran out of time; the elements would be incomplete
        raise _ServerBusy(remark, too_big="timed out" in remark or "out of memory" in remark)
    return data.get("elements", [])


def overpass_servers():
    return [u.strip() for u in current_app.config["OVERPASS_URL"].split(",") if u.strip()]


def overpass(query_text, rounds=4, wait_seconds=15, on_wait=None):
    """Ask the free map servers, trying each one in turn and waiting longer between rounds.

    The public servers are often at capacity for a few minutes at a time, so a search
    keeps trying for several minutes before giving up. on_wait(message) reports progress.
    """
    servers = overpass_servers()
    too_big = False
    for attempt in range(rounds):
        for url in servers:
            try:
                return _ask_overpass(url, query_text)
            except _ServerBusy as exc:
                too_big = too_big or exc.too_big
                current_app.logger.info("Map server %s: %s", url, exc)
        if attempt < rounds - 1:
            wait = wait_seconds * 2 ** attempt
            if on_wait:
                on_wait(f"The free map servers are busy; trying again in {wait} seconds "
                        f"(attempt {attempt + 2} of {rounds})…")
            time.sleep(wait)
    if too_big:
        raise SourcingError("This area has too many places for the free map servers to finish in time. "
                            "Try a smaller radius, then use “Search wider” in steps.")
    raise SourcingError("The free map servers are all busy right now. Wait a few minutes and press Try again.")


def _matches(tags, tag, op, value):
    actual = tags.get(tag)
    if actual is None:
        return False
    return actual == value if op == "=" else re.search(value, actual) is not None


def classify(tags, categories):
    """Which of the requested categories does this place belong to?"""
    for key in categories:
        if any(_matches(tags, *f) for f in SEARCH_FILTERS[key]):
            return key
    return None


def haversine_miles(lat1, lon1, lat2, lon2):
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _clean_url(url):
    if not url:
        return None
    url = url.strip().split(";")[0].strip()
    if url and not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url or None


DUPLICATE_MILES = 0.5


def _merge_duplicates(places):
    """The map often has one school twice (its building and its grounds). Keep the first, fill in
    anything it lacks from the copy, and mark the copy skipped."""
    first = {}
    for p in places:
        if p["skip_reason"]:
            continue
        key = (p["category"], re.sub(r"[^a-z0-9]", "", p["name"].lower()))
        twin = first.get(key)
        if twin is not None and (
                haversine_miles(twin["lat"], twin["lon"], p["lat"], p["lon"]) <= DUPLICATE_MILES
                or (p["website"] and p["website"] == twin["website"])):
            for field in ("address", "city", "state", "postcode", "phone", "website", "email"):
                twin[field] = twin[field] or p[field]
            p["skip_reason"] = "Listed twice on the map"
        elif twin is None:
            first[key] = p


def parse_elements(elements, center_lat, center_lon, categories, max_per_category=150, known=()):
    """Turn raw Overpass elements into clean, de-duplicated place dicts.

    Only the closest max_per_category new places per category are kept; places in `known`
    (already venues) are always kept and don't count, so searching wider finds the next ones out.
    """
    seen, places = set(), []
    for el in elements:
        tags = el.get("tags") or {}
        name = (tags.get("name") or "").strip()
        if not name:
            continue
        key = f"{el.get('type')}/{el.get('id')}"
        if key in seen:
            continue
        category = classify(tags, categories)
        if category is None:
            continue
        lat = el.get("lat", (el.get("center") or {}).get("lat"))
        lon = el.get("lon", (el.get("center") or {}).get("lon"))
        if lat is None or lon is None:
            continue
        seen.add(key)
        street = " ".join(p for p in (tags.get("addr:housenumber"), tags.get("addr:street")) if p)
        places.append(
            {
                "osm_key": key,
                "name": name,
                "category": category,
                "address": street or None,
                "city": tags.get("addr:city"),
                "state": tags.get("addr:state"),
                "postcode": tags.get("addr:postcode"),
                "lat": lat,
                "lon": lon,
                "distance_miles": round(haversine_miles(center_lat, center_lon, lat, lon), 1),
                "phone": tags.get("phone") or tags.get("contact:phone"),
                "website": _clean_url(tags.get("website") or tags.get("contact:website") or tags.get("url")),
                "email": (tags.get("email") or tags.get("contact:email") or "").split(";")[0].strip().lower() or None,
                "skip_reason": skip_reason(name, category, tags),
                "wikidata": tags.get("wikidata"),
                "operator_wikidata": tags.get("operator:wikidata"),
            }
        )
        website = places[-1]["website"]
        places[-1]["tier"], places[-1]["tier_reasons"] = venue_tiers.combine(
            venue_tiers.map_signals(name, category, tags, website))
    places.sort(key=lambda p: p["distance_miles"])
    _merge_duplicates(places)
    # Keep the closest N new places per category so huge radii don't flood the list
    # (skipped places and ones that are already venues don't count).
    counts, kept = {}, []
    for place in places:
        if place["skip_reason"] or place["osm_key"] in known:
            kept.append(place)
            continue
        counts[place["category"]] = counts.get(place["category"], 0) + 1
        if counts[place["category"]] <= max_per_category:
            kept.append(place)
    return kept


def wants_high_end(form):
    """High-end only unless the form says "All venues" (the default for new stops and searches)."""
    choice = form.get("venues")
    if choice in ("high", "all"):
        return choice == "high"
    if "high_end" in form:
        return form.get("high_end") == "1"
    return True


def create_search(location, radius_miles, categories, user_id, tour_id=None, stop_id=None, high_end=False):
    return execute(
        "INSERT INTO searches (location_query, radius_miles, categories, created_by, created_at, tour_id, stop_id, "
        "high_end) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (location, radius_miles, json.dumps(categories), user_id, now_iso(), tour_id, stop_id, 1 if high_end else 0),
    )


def run_search(search_id):
    """Background job: geocode, query the map, store results."""
    search = query("SELECT * FROM searches WHERE id = ?", (search_id,), one=True)
    categories = json.loads(search["categories"])
    execute("UPDATE searches SET status = 'running' WHERE id = ?", (search_id,))
    try:
        lat, lon, display = geocode(search["location_query"])
        execute("UPDATE searches SET lat = ?, lon = ?, display_name = ? WHERE id = ?", (lat, lon, display, search_id))
        def note(message):
            execute("UPDATE searches SET error = ? WHERE id = ?", (message, search_id))

        elements = overpass(build_overpass_query(lat, lon, search["radius_miles"], categories), on_wait=note)
        known = {r["osm_key"] for r in query("SELECT osm_key FROM leads WHERE osm_key IS NOT NULL")}
        places = parse_elements(elements, lat, lon, categories, current_app.config["MAX_RESULTS_PER_CATEGORY"], known)
        conn = get_db()
        for p in places:
            existing = conn.execute("SELECT id FROM leads WHERE osm_key = ?", (p["osm_key"],)).fetchone()
            conn.execute(
                "INSERT INTO search_results (search_id, osm_key, name, category, address, city, state, postcode, "
                "lat, lon, distance_miles, phone, website, email, lead_id, skip_reason, tier, tier_reasons, "
                "wikidata, operator_wikidata, website_source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    search_id, p["osm_key"], p["name"], p["category"], p["address"], p["city"], p["state"],
                    p["postcode"], p["lat"], p["lon"], p["distance_miles"], p["phone"], p["website"], p["email"],
                    existing["id"] if existing else None, p.get("skip_reason"), p.get("tier"),
                    json.dumps(p.get("tier_reasons") or []), p.get("wikidata"), p.get("operator_wikidata"),
                    "map" if p["website"] else None,
                ),
            )
        shown = sum(1 for p in places if not p.get("skip_reason"))
        conn.execute("UPDATE searches SET status = 'finding_emails', result_count = ?, error = NULL WHERE id = ?",
                     (shown, search_id))
        conn.commit()
        if search["stop_id"]:
            # A tour stop's search: its venues join the tour right away; emails fill in as they're found.
            from .tours import add_search_venues

            add_search_venues(search_id)
    except Exception as exc:  # store any failure so the page can show it
        message = str(exc) if isinstance(exc, SourcingError) else f"Unexpected error: {exc}"
        execute("UPDATE searches SET status = 'error', error = ?, finished_at = ? WHERE id = ?", (message, now_iso(), search_id))
        if not isinstance(exc, SourcingError):
            current_app.logger.exception("Search %s failed", search_id)
        return
    try:
        find_result_emails(search_id)
    except Exception:  # the places were found; a lookup problem shouldn't hide them
        current_app.logger.exception("Email lookup for search %s failed", search_id)
    execute("UPDATE searches SET status = 'done', finished_at = ? WHERE id = ?", (now_iso(), search_id))


def _save_people(result_id, people):
    """People named on the venue's site without an email, for the result and its lead."""
    if not people:
        return
    data = json.dumps(people)
    execute("UPDATE search_results SET people = ? WHERE id = ?", (data, result_id), commit=False)
    execute("UPDATE leads SET people = ? WHERE id = (SELECT lead_id FROM search_results WHERE id = ?)",
            (data, result_id))


def _save_phone(result_id, phone):
    """A phone number from the venue's website, for places the map had none for (and their leads)."""
    if not phone:
        return
    execute("UPDATE search_results SET phone = ? WHERE id = ? AND COALESCE(phone, '') = ''", (phone, result_id),
            commit=False)
    execute("UPDATE leads SET phone = ? WHERE COALESCE(phone, '') = '' AND id = "
            "(SELECT lead_id FROM search_results WHERE id = ?)", (phone, result_id))


def find_result_emails(search_id):
    """Second half of a search: read each place's website for contacts, several sites at a time,
    so the results page shows emails before anyone decides what to add. Afterwards, addresses
    that turned up for several venues are marked and taken off as main emails."""
    from . import enrich
    try:
        _find_result_emails(search_id)
    finally:
        enrich.flag_shared_contacts(search_id)


def fill_websites(search_id):
    """Websites for places the map lists without one (see crm/websites.py). Returns how many found."""
    from . import enrich, websites

    rows = query("SELECT r.*, l.website AS lead_website, l.website_source AS lead_source FROM search_results r "
                 "LEFT JOIN leads l ON l.id = r.lead_id WHERE r.search_id = ? AND r.skip_reason IS NULL "
                 "AND COALESCE(r.website, '') = '' ORDER BY r.distance_miles", (search_id,))
    if not rows:
        return 0
    found = {r["id"]: (r["lead_website"], r["lead_source"]) for r in rows if r["lead_website"]}
    rest = [r for r in rows if r["id"] not in found]
    agent = enrich.user_agent()
    own = websites.wikidata_websites([r["wikidata"] for r in rest], agent)
    systems = websites.wikidata_websites([r["operator_wikidata"] for r in rest if r["category"] == "library"], agent)
    for r in rest:
        if r["wikidata"] in own:
            found[r["id"]] = (own[r["wikidata"]], "wikidata")
        elif r["category"] == "library" and r["operator_wikidata"] in systems:
            found[r["id"]] = (systems[r["operator_wikidata"]], "library_system")
    key = current_app.config.get("BRAVE_SEARCH_API_KEY")
    todo = [dict(r) for r in rest if r["id"] not in found]
    if key and todo:
        # Searches cost credits: a place searched before (by any search) isn't searched again.
        before = websites.searched_before([r["osm_key"] for r in todo])
        for r in todo:
            if before.get(r["osm_key"]):
                found[r["id"]] = (before[r["osm_key"]], "web_search")
        todo = [r for r in todo if r["osm_key"] not in before][:current_app.config.get("WEBSITE_SEARCH_LIMIT", 150)]
    if key and todo:
        limiter = websites.RateLimiter(1.1)   # the free Brave plan allows one search a second
        fetcher_agent = agent

        def one(place):
            return place["id"], websites.search_website(place, key, enrich._Fetcher(fetcher_agent), limiter=limiter)

        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="crm-site") as pool:
            keys = {r["id"]: r["osm_key"] for r in todo}
            for result_id, url in pool.map(one, todo):
                websites.remember_search(keys[result_id], url)
                if url:
                    found[result_id] = (url, "web_search")
    for result_id, (url, source) in found.items():
        _save_website(result_id, url, source)
    return len(found)


def _save_website(result_id, url, source):
    """A website found for a place (and its venue, if it has none yet); re-scores its budget tier."""
    from . import venue_tiers

    row = query("SELECT * FROM search_results WHERE id = ?", (result_id,), one=True)
    tier, reasons = venue_tiers.rescore(row["name"], row["category"], url, json.loads(row["tier_reasons"] or "[]"))
    execute("UPDATE search_results SET website = ?, website_source = ?, tier = ?, tier_reasons = ? WHERE id = ?",
            (url, source, tier, json.dumps(reasons), result_id))
    lead = query("SELECT * FROM leads WHERE id = ?", (row["lead_id"],), one=True) if row["lead_id"] else None
    if lead and not lead["website"]:
        tier, reasons = venue_tiers.rescore(lead["name"], lead["category"], url, json.loads(lead["tier_reasons"] or "[]"))
        execute("UPDATE leads SET website = ?, website_source = ?, tier = ?, tier_reasons = ?, "
                "email_status = CASE WHEN email_status = 'not_found' THEN 'missing' ELSE email_status END WHERE id = ?",
                (url, source, tier, json.dumps(reasons), lead["id"]))


def _find_result_emails(search_id):
    from . import enrich

    fill_websites(search_id)

    # Places already in the CRM whose website was checked before: show what was found then.
    execute(
        "UPDATE search_results SET lookup_status = 'done', "
        "email_candidates = (SELECT COALESCE(l.email_candidates, '[]') FROM leads l WHERE l.id = search_results.lead_id) "
        "WHERE search_id = ? AND lead_id IN (SELECT id FROM leads WHERE (email_candidates IS NOT NULL "
        "OR email_status != 'missing') AND COALESCE(search_id, 0) != ?)", (search_id, search_id))
    execute(
        "UPDATE search_results SET lookup_status = 'pending' WHERE search_id = ? AND lookup_status IS NULL "
        "AND website IS NOT NULL AND website != '' AND skip_reason IS NULL", (search_id,))
    execute("UPDATE search_results SET lookup_status = 'done' WHERE search_id = ? AND lookup_status IS NULL "
            "AND (website IS NULL OR website = '') AND skip_reason IS NULL", (search_id,))
    rows = query("SELECT id, name, website, category FROM search_results WHERE search_id = ? AND lookup_status = 'pending' "
                 "ORDER BY distance_miles", (search_id,))
    execute("UPDATE searches SET emails_total = ?, emails_checked = 0 WHERE id = ?", (len(rows), search_id))
    if not rows:
        return
    agent = enrich.user_agent()
    workers = max(1, current_app.config.get("EMAIL_LOOKUP_WORKERS", 8))

    # Pass 1 (quick): read each website's pages. Results show up within a minute or so.
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="crm-email") as pool:
        futures = {pool.submit(enrich.lookup, r["website"], r["category"], agent, False, r["name"]): r["id"] for r in rows}
        for future in as_completed(futures):
            result_id = futures[future]
            result = future.result()
            candidates = result["contacts"]
            execute("UPDATE search_results SET lookup_status = 'done', email_candidates = ?, contact_form_url = ? WHERE id = ?",
                    (json.dumps(candidates), result["contact_form"], result_id), commit=False)
            _save_phone(result_id, result.get("phone"))
            _save_people(result_id, result.get("people"))
            _save_tier(result_id, result)
            execute("UPDATE searches SET emails_checked = emails_checked + 1 WHERE id = ?", (search_id,))
            # Added to the CRM while we were still looking? Give the lead what we found.
            lead = query("SELECT l.id, l.email_candidates FROM search_results r JOIN leads l ON l.id = r.lead_id "
                         "WHERE r.id = ?", (result_id,), one=True)
            if lead and lead["email_candidates"] is None:
                if result["contact_form"]:
                    execute("UPDATE leads SET contact_form_url = COALESCE(contact_form_url, ?) WHERE id = ?",
                            (result["contact_form"], lead["id"]))
                enrich.apply_candidates(lead["id"], candidates, user_id=None, moved_to=result.get("moved_to"))

    _add_high_end(search_id)

    # Pass 2 (closer look): where nobody useful turned up, open the pages in a real browser, for
    # staff directories built with JavaScript. Slower, so it runs after everything else is shown.
    if not (current_app.config.get("RENDER_PAGES", True) and enrich._Renderer.available()):
        return
    ids = [r["id"] for r in rows]
    weak = query(f"SELECT id, name, website, category, email_candidates, contact_form_url FROM search_results "
                 f"WHERE id IN ({','.join('?' * len(ids))}) AND email_candidates NOT LIKE '%\"match\": \"best\"%' "
                 f"AND email_candidates NOT LIKE '%\"match\": \"good\"%' ORDER BY distance_miles", ids)
    if not weak:
        return
    execute(f"UPDATE search_results SET lookup_status = 'deep' WHERE id IN ({','.join('?' * len(weak))})",
            [r["id"] for r in weak])
    execute("UPDATE searches SET emails_total = emails_total + ? WHERE id = ?", (len(weak), search_id))
    by_id = {r["id"]: r for r in weak}
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="crm-email-deep") as pool:
        futures = {pool.submit(enrich.lookup, r["website"], r["category"], agent, True, r["name"]): r["id"] for r in weak}
        for future in as_completed(futures):
            result_id = futures[future]
            old = by_id[result_id]
            result = future.result()
            old_contacts = json.loads(old["email_candidates"] or "[]")
            new_contacts = result["contacts"]
            better = bool(new_contacts) and (
                not old_contacts
                or enrich.MATCH_RANK[new_contacts[0]["match"]] > enrich.MATCH_RANK[old_contacts[0]["match"]]
                or len(new_contacts) > len(old_contacts))
            contacts = new_contacts if better else old_contacts
            form = old["contact_form_url"] or result["contact_form"]
            execute("UPDATE search_results SET lookup_status = 'done', email_candidates = ?, contact_form_url = ? WHERE id = ?",
                    (json.dumps(contacts), form, result_id), commit=False)
            _save_phone(result_id, result.get("phone"))
            _save_people(result_id, result.get("people"))
            if result.get("tier_signals"):
                _save_tier(result_id, result)
            execute("UPDATE searches SET emails_checked = emails_checked + 1 WHERE id = ?", (search_id,))
            lead = query("SELECT l.id FROM search_results r JOIN leads l ON l.id = r.lead_id WHERE r.id = ?",
                         (result_id,), one=True)
            if lead:
                if form:
                    execute("UPDATE leads SET contact_form_url = COALESCE(contact_form_url, ?) WHERE id = ?", (form, lead["id"]))
                if better:
                    enrich.apply_candidates(lead["id"], contacts, user_id=None)


def _save_tier(result_id, result):
    """A website reading changes the result's budget tier (and its venue's, if already added)."""
    from .enrich import save_tier

    if result.get("moved_to"):
        return
    save_tier("search_results", result_id, result.get("tier_signals"))
    row = query("SELECT lead_id, tier, tier_reasons FROM search_results WHERE id = ?", (result_id,), one=True)
    if row and row["lead_id"]:
        save_tier("leads", row["lead_id"], result.get("tier_signals"))


def _add_high_end(search_id):
    """High-end-only stops: venues whose website showed they're high-end join the tour now."""
    from .tours import add_search_venues

    search = query("SELECT high_end, stop_id FROM searches WHERE id = ?", (search_id,), one=True)
    if search and search["high_end"] and search["stop_id"]:
        add_search_venues(search_id)


def import_results(search_id, result_ids, user_id, owner_id=None, log=True):
    """Turn selected search results into leads. Returns the new lead ids."""
    search = query("SELECT * FROM searches WHERE id = ?", (search_id,), one=True)
    if not result_ids:
        return []
    placeholders = ",".join("?" * len(result_ids))
    rows = query(
        f"SELECT * FROM search_results WHERE search_id = ? AND id IN ({placeholders})",
        (search_id, *result_ids),
    )
    conn = get_db()
    created = []
    looked_up = []
    for r in rows:
        if r["lead_id"]:
            continue
        existing = conn.execute("SELECT id FROM leads WHERE osm_key = ?", (r["osm_key"],)).fetchone()
        if existing:
            conn.execute("UPDATE search_results SET lead_id = ? WHERE id = ?", (existing["id"], r["id"]))
            continue
        now = now_iso()
        cur = conn.execute(
            "INSERT INTO leads (name, category, address, city, state, postcode, lat, lon, phone, website, email, "
            "email_status, owner_id, source, osm_key, search_id, contact_form_url, people, tier, tier_reasons, "
            "website_source, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'osm', ?,?,?,?,?,?,?,?,?)",
            (
                r["name"], r["category"], r["address"], r["city"], r["state"], r["postcode"], r["lat"], r["lon"],
                r["phone"], r["website"], r["email"], "found" if r["email"] else "missing", owner_id,
                r["osm_key"], search_id, r["contact_form_url"], r["people"], r["tier"], r["tier_reasons"],
                r["website_source"], now, now,
            ),
        )
        lead_id = cur.lastrowid
        conn.execute("UPDATE search_results SET lead_id = ? WHERE id = ?", (lead_id, r["id"]))
        if r["lookup_status"] in ("done", "deep"):  # "deep": a closer look is still running; it updates the lead after
            looked_up.append((lead_id, json.loads(r["email_candidates"] or "[]")))
        if log:
            activity.log(lead_id, "created",
                         f"Added from a search within {search['radius_miles']:g} mi of {search['location_query']} "
                         f"({r['distance_miles']} mi away)", user_id=user_id, commit=False)
        created.append(lead_id)
    conn.commit()
    # The search already read their websites: copy over the contacts it found.
    from .enrich import apply_candidates, flag_shared_contacts

    for lead_id, candidates in looked_up:
        apply_candidates(lead_id, candidates, user_id=user_id)
    if looked_up:
        flag_shared_contacts(search_id, user_id=user_id)
    return created
