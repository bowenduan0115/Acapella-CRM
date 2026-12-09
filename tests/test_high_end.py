"""The high-end filter: venues likely to have a budget for performers."""
from crm import enrich, sourcing, venue_tiers
from crm.db import query, scalar
from test_tours import make_tour


def _tier(name, category, tags=None, website=None, site_text=""):
    reasons = venue_tiers.map_signals(name, category, tags or {}, website)
    reasons += venue_tiers.site_signals(site_text, category)
    return venue_tiers.combine(reasons)[0]


def test_map_and_website_signals():
    assert _tier("The Harker School", "school", website="harker.org", site_text="Tuition and financial aid") == "high"
    assert _tier("Menlo Country Day School", "school") == "high"
    assert _tier("Lowell Elementary School", "school", website="https://lowell.sjusd.org/") is None   # public, not hopeless
    assert _tier("Rocketship Mosaic", "school", website="rocketshipschools.org") == "low"
    assert _tier("Lincoln Elementary", "school", site_text="We are a Title I school") == "low"
    assert _tier("Belmont Village Sunnyvale", "senior_living") == "high"
    assert _tier("The Terraces", "senior_living", site_text="A life plan community with an entrance fee") == "high"
    assert _tier("Valley Convalescent Hospital", "senior_living") is None
    assert _tier("Valley Convalescent Hospital", "senior_living", site_text="We accept Medi-Cal") == "low"
    assert _tier("Japantown Senior Apartments", "senior_living") == "low"
    assert _tier("Oak Assisted Living", "senior_living") is None   # one sign isn't enough
    assert _tier("Oak Assisted Living", "senior_living", site_text="Our life enrichment calendar") == "high"
    assert _tier("St. Mary School", "school", tags={"operator:type": "private"}) == "high"


ELEMENTS = [
    {"type": "node", "id": 11, "lat": 41.31, "lon": -72.92,
     "tags": {"amenity": "school", "name": "Hopkins Country Day School", "website": "hopkins.edu"}},
    {"type": "node", "id": 12, "lat": 41.32, "lon": -72.93,
     "tags": {"amenity": "school", "name": "Elm Street School", "website": "https://elm.nhps.net/"}},
    {"type": "node", "id": 13, "lat": 41.33, "lon": -72.94,
     "tags": {"amenity": "school", "name": "Foote Academy", "website": "foote.org"}},
]


def test_a_high_end_stop_keeps_only_high_end_venues(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS)

    def site(website, *a, **kw):   # Foote's website says it charges tuition
        text = "Tuition and fees" if "foote" in website else "Welcome"
        return {"contacts": [], "contact_form": None, "phone": None,
                "tier_signals": venue_tiers.site_signals(text, "school")}
    monkeypatch.setattr(enrich, "find_site", site)
    tour_id = make_tour(admin)
    admin.post(f"/tours/{tour_id}/stops", data={"place": "New Haven, CT", "radius": "5", "categories": ["school"],
                                                 "high_end": "1"})
    with app.app_context():
        names = sorted(r["name"] for r in query(
            "SELECT l.name FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = ?", (tour_id,)))
        # Hopkins by its name; Foote once its website showed tuition; the district school stays off.
        assert names == ["Foote Academy", "Hopkins Country Day School"]
        assert scalar("SELECT tier FROM search_results WHERE name = 'Elm Street School'") != "high"
        foote = query("SELECT * FROM leads WHERE name = 'Foote Academy'", one=True)
        assert foote["tier"] == "high" and "Charges tuition" in foote["tier_reasons"]
    page = admin.get(f"/tours/{tour_id}/venues?show=high").data.decode()
    assert "💎 High-end" in page and "Hopkins Country Day School" in page
    assert "Budget signals" in admin.get(f"/leads/{foote['id']}").data.decode()
    with app.app_context():
        search_id = scalar("SELECT id FROM searches")
    # The search page opens on the high-end venues; the others are one click away.
    page = admin.get(f"/find/{search_id}").data.decode()
    assert "Hopkins Country Day School" in page and "Elm Street School" not in page
    assert "Elm Street School" in admin.get(f"/find/{search_id}?show=all").data.decode()
    assert "Foote Academy" in admin.get("/leads/?tier=high").data.decode()


def test_public_magnets_and_charters_are_not_high_end():
    assert _tier("Riverside Magnet School", "school", site_text="A tuition-free public magnet school") == "low"
    assert _tier("Elm City College Preparatory", "school") is None
    assert _tier("Capital Preparatory Magnet School", "school") is None
    assert _tier("Watkinson School", "school", site_text="Tuition & Financial Aid. An independent school.") == "high"


def test_high_end_is_the_default_and_all_venues_is_a_choice(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS)
    page = admin.get("/find/").data.decode()
    assert 'name="venues" value="high"  checked' in page or 'value="high" checked' in page.replace("  ", " ")
    default = admin.post("/find/", data={"location": "New Haven, CT", "radius": "5", "categories": ["school"]})
    everything = admin.post("/find/", data={"location": "New Haven, CT", "radius": "5", "categories": ["school"],
                                            "venues": "all"})
    with app.app_context():
        assert [r["high_end"] for r in query("SELECT high_end FROM searches ORDER BY id")] == [1, 0]
    assert "Elm Street School" not in admin.get(default.location).data.decode()
    assert "Elm Street School" in admin.get(everything.location).data.decode()
    tour_id = make_tour(admin)
    admin.post(f"/tours/{tour_id}/stops", data={"place": "New Haven, CT", "radius": "5", "categories": ["school"]})
    with app.app_context():
        assert scalar("SELECT high_end FROM tour_stops") == 1


def test_libraries_and_churches_count_as_high_end_except_non_venues():
    # A library or church needs one more sign on top of what it starts with.
    assert _tier("Mitchell Library", "library") is None
    assert _tier("Mitchell Library", "library", site_text="Friends of the Mitchell Library") == "high"
    assert _tier("Hagaman Memorial Library", "library") == "high"                    # a public library
    assert _tier("Almaden Branch Library", "library", website="https://www.sjpl.org/almaden") == "high"
    assert _tier("Cupertino Library", "library", website="https://sccld.org/locations/cupertino/") == "high"
    assert _tier("Central Park Library", "library", website="http://library.santaclaraca.gov/index.aspx") == "high"
    assert _tier("Tanner Philosophy Library", "library", website="http://library.stanford.edu/philosophy") == "low"
    assert _tier("Branner Earth Sciences Library", "library") != "high"
    assert _tier("Saint Thomas Episcopal Church Library", "library") != "high"
    assert _tier("Crown Library", "library") is None
    assert _tier("Holy Cross Church", "worship", website="https://holycrosssj.org/") == "high"
    assert _tier("Ward meetinghouse", "worship", website="https://www.churchofjesuschrist.org/") is None
    assert _tier("Notre Dame High School Chapel", "worship", website="https://ndsj.org") != "high"
    assert _tier("Free Library of Philadelphia", "library", site_text="Free concerts every Sunday") == "high"
    assert _tier("Little Free Library #4521", "library", site_text="Friends of the Library") != "high"
    assert _tier("Hillhouse High School Library", "library", site_text="Friends of the Library") != "high"
    assert _tier("Trinity Episcopal Church", "worship") is None
    assert _tier("Trinity Episcopal Church", "worship", site_text="Our choirs and organist") == "high"
    assert _tier("Cathedral of St. Joseph", "worship") == "high"
    assert _tier("Congregation Mishkan Israel", "worship", site_text="Concert series") == "high"
    assert _tier("Yale New Haven Hospital Chapel", "worship", site_text="choir") != "high"
    assert _tier("Our Lady Wayside Shrine", "worship") != "high"
    assert _tier("Roadside cross", "worship", tags={"historic": "wayside_cross"}) != "high"


def test_rescore_relabels_stored_venues(admin, app):
    with app.app_context():
        from crm.db import execute

        execute("INSERT INTO leads (name, category, status, created_at, updated_at, tier_reasons) "
                "VALUES ('Mitchell Library', 'library', 'new', '2026-01-01', '2026-01-01', ?)",
                ('[{"label": "Has a Friends group (funds programs)", "points": 1, "source": "site"}]',))
        enrich.rescore_tiers()
        row = query("SELECT tier, tier_reasons FROM leads WHERE name = 'Mitchell Library'", one=True)
        assert row["tier"] == "high"
        assert "Friends group" in row["tier_reasons"] and "Library (many budget" in row["tier_reasons"]


def test_schools_and_senior_homes_have_more_ways_in():
    assert _tier("Educational Center for the Arts", "school", site_text="Our auditorium and chorus") == "high"
    assert _tier("Co-op High School of Performing Arts", "school") == "high"
    assert _tier("St. Rose of Lima School", "school") is None
    assert _tier("St. Rose of Lima School", "school", tags={"operator:type": "religious"}) == "high"
    assert _tier("Elm St. School", "school") is None          # a street, not a saint
    assert _tier("Wilbur Cross High School", "school", website="https://wilburcross.nhps.net/",
                 site_text="Choir concert in the auditorium. Support our PTO") == "high"
    assert _tier("Arden Courts Memory Care", "senior_living", site_text="Live music every week") == "high"
    assert _tier("Westview Nursing and Rehab", "senior_living",
                 site_text="Life enrichment: live music and entertainment") is None
    assert _tier("Westview Nursing and Rehab", "senior_living",
                 site_text="Life enrichment, live music, chef-prepared meals") == "high"


def test_rescore_reweighs_stored_website_reasons():
    _, reasons = venue_tiers.rescore("Lowell Elementary", "school", None,
                                     [{"label": "Tuition-free (public)", "points": -2, "source": "site"}])
    assert reasons[0]["points"] == -1
