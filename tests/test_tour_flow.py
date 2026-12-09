"""The tour-centered flow: stops find venues on their own, reach out, book gigs."""
from crm import enrich, sourcing
from crm.db import query, scalar
from test_app import OVERPASS_ELEMENTS
from test_tours import make_tour

NEAR = OVERPASS_ELEMENTS[:3]   # Main Library, Sunrise (has an email), a nameless place
WIDE = OVERPASS_ELEMENTS        # ...plus Elm Assisted Living further out


def _fake_map(monkeypatch, elements):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: elements)
    monkeypatch.setattr(enrich, "find_site", lambda website, *a, **kw: {
        "contacts": [{"email": "events@mainlib.org", "name": "Ann Lee", "role": "Programs Librarian", "match": "best"}],
        "contact_form": None, "phone": "(203) 555-0100"})


def _add_stop(client, tour_id, **fields):
    data = {"place": "New Haven, CT", "start_date": "2027-03-02", "end_date": "2027-03-03", "radius": "5",
            "categories": ["library", "senior_living"], "venues": "all"}
    data.update(fields)
    return client.post(f"/tours/{tour_id}/stops", data=data)


def _venues(app, tour_id):
    with app.app_context():
        return sorted(r["name"] for r in query(
            "SELECT l.name FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE lt.tour_id = ?", (tour_id,)))


def test_adding_a_stop_finds_venues_that_join_the_tour(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    tour_id = make_tour(admin)
    resp = _add_stop(admin, tour_id)
    assert resp.status_code == 302
    assert _venues(app, tour_id) == ["Main Library", "Sunrise Senior Living"]
    with app.app_context():
        lib = query("SELECT * FROM leads WHERE name = 'Main Library'", one=True)
        assert (lib["email"], lib["contact_name"], lib["phone"]) == ("events@mainlib.org", "Ann Lee", "(203) 555-0100")
        stop_id = scalar("SELECT id FROM tour_stops WHERE tour_id = ?", (tour_id,))
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE stop_id = ?", (stop_id,)) == 2
    page = admin.get(f"/tours/{tour_id}").data.decode()
    assert "New Haven, CT" in page and "2</a>" in page or "<strong>2</strong> venues" in page
    for tab in ("venues", "reach-out", "schedule"):
        assert admin.get(f"/tours/{tour_id}/{tab}").status_code == 200


def test_search_wider_adds_new_venues_but_not_removed_ones(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    tour_id = make_tour(admin)
    _add_stop(admin, tour_id)
    with app.app_context():
        stop_id = scalar("SELECT id FROM tour_stops")
        sunrise = scalar("SELECT id FROM leads WHERE name = 'Sunrise Senior Living'")
    admin.post(f"/tours/{tour_id}/venues/{sunrise}/remove")
    assert _venues(app, tour_id) == ["Main Library"]
    _fake_map(monkeypatch, WIDE)
    admin.post(f"/tours/{tour_id}/stops/{stop_id}/wider", data={"radius": "15"})
    assert _venues(app, tour_id) == ["Elm Assisted Living", "Main Library"]  # Sunrise stays off
    with app.app_context():
        assert scalar("SELECT radius_miles FROM tour_stops WHERE id = ?", (stop_id,)) == 15
        assert scalar("SELECT COUNT(*) FROM leads") == 3  # no duplicates
    page = admin.get(f"/tours/{tour_id}/venues").data.decode()
    assert "taken off this tour" in page and "Sunrise Senior Living" in page
    admin.post(f"/tours/{tour_id}/venues/{sunrise}/restore")
    assert "Sunrise Senior Living" in _venues(app, tour_id)


def test_adding_venue_types_to_a_stop_searches_for_them(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    tour_id = make_tour(admin)
    _add_stop(admin, tour_id, categories=["library"])
    assert _venues(app, tour_id) == ["Main Library"]
    with app.app_context():
        stop_id = scalar("SELECT id FROM tour_stops")
    resp = admin.post(f"/tours/{tour_id}/stops/{stop_id}/edit", data={
        "place": "New Haven, CT", "categories": ["library", "senior_living"], "venues": "all"}, follow_redirects=True)
    assert "Searching 5 miles around New Haven, CT for Retirement &amp; senior living" in resp.data.decode()
    assert _venues(app, tour_id) == ["Main Library", "Sunrise Senior Living"]
    with app.app_context():
        # Only the new type was searched, at the same radius.
        latest = query("SELECT categories, radius_miles FROM searches ORDER BY id DESC LIMIT 1", one=True)
        assert (latest["categories"], latest["radius_miles"]) == ('["senior_living"]', 5)
        assert scalar("SELECT COUNT(*) FROM searches") == 2
    # Saving without new types doesn't search again.
    admin.post(f"/tours/{tour_id}/stops/{stop_id}/edit", data={
        "place": "New Haven, CT", "categories": ["senior_living", "library"], "venues": "all", "notes": "Hi"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM searches") == 2


def test_search_again_keeps_the_radius(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    tour_id = make_tour(admin)
    _add_stop(admin, tour_id)
    with app.app_context():
        stop_id = scalar("SELECT id FROM tour_stops")
    assert "Search again" in admin.get(f"/tours/{tour_id}").data.decode()
    _fake_map(monkeypatch, WIDE)   # the map has a new place since
    admin.post(f"/tours/{tour_id}/stops/{stop_id}/again")
    assert _venues(app, tour_id) == ["Elm Assisted Living", "Main Library", "Sunrise Senior Living"]
    with app.app_context():
        assert scalar("SELECT radius_miles FROM tour_stops WHERE id = ?", (stop_id,)) == 5
        assert scalar("SELECT radius_miles FROM searches ORDER BY id DESC LIMIT 1") == 5
        assert scalar("SELECT COUNT(*) FROM leads") == 3


def test_reach_out_sorts_venues_by_next_step(admin, app, monkeypatch):
    _fake_map(monkeypatch, WIDE)
    monkeypatch.setattr(enrich, "find_site", lambda website, *a, **kw: {"contacts": [], "contact_form": None, "phone": None})
    tour_id = make_tour(admin)
    _add_stop(admin, tour_id, radius="15")
    with app.app_context():
        elm = scalar("SELECT id FROM leads WHERE name = 'Elm Assisted Living'")
    admin.post(f"/leads/{elm}/edit", data={"name": "Elm Assisted Living", "category": "senior_living", "phone": "203-555-0199",
                                          "status": "new"})
    page = admin.get(f"/tours/{tour_id}/reach-out").data.decode()
    ready = page.split("Ready to email")[1].split("Call or use their website")[0]
    call = page.split("Call or use their website")[1]
    assert "Sunrise Senior Living" in ready and "info@sunrise.example" in ready
    assert "Elm Assisted Living" in call.split("No contact info yet")[0]
    assert "Main Library" in page.split("No contact info yet")[1]
    assert "Start emailing" in page  # setup creates starter email sequences


def test_gigs_book_the_venue_and_export_a_calendar(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    tour_id = make_tour(admin)
    _add_stop(admin, tour_id)
    with app.app_context():
        lib = scalar("SELECT id FROM leads WHERE name = 'Main Library'")
    admin.post(f"/tours/{tour_id}/gigs", data={"lead_id": lib, "gig_date": "2027-03-02", "start_time": "19:00",
                                               "end_time": "", "notes": "Community room"})
    with app.app_context():
        assert scalar("SELECT status FROM leads WHERE id = ?", (lib,)) == "booked"
        gig = query("SELECT * FROM gigs", one=True)
        assert gig["stop_id"] == scalar("SELECT id FROM tour_stops") and gig["start_time"] == "19:00"
    page = admin.get(f"/tours/{tour_id}/schedule").data.decode()
    assert "Main Library" in page and "7:00 PM" in page and "Community room" in page
    ics = admin.get(f"/tours/{tour_id}/schedule.ics")
    body = ics.data.decode()
    assert ics.mimetype == "text/calendar"
    assert "DTSTART:20270302T190000" in body and "DTEND:20270302T194500" in body and "SUMMARY:Gig: Main Library" in body
    assert "Main Library" in admin.get("/gigs/").data.decode()
    # From a venue's own page, without a tour.
    with app.app_context():
        sunrise = scalar("SELECT id FROM leads WHERE name = 'Sunrise Senior Living'")
    admin.post("/gigs/new", data={"lead_id": sunrise, "gig_date": "2027-04-10"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM gigs") == 2
        gig_id = scalar("SELECT id FROM gigs WHERE lead_id = ?", (sunrise,))
    admin.post(f"/gigs/{gig_id}/delete")
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM gigs") == 1


def test_removing_a_stop_keeps_venues_youve_talked_to(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    tour_id = make_tour(admin)
    _add_stop(admin, tour_id)
    with app.app_context():
        stop_id = scalar("SELECT id FROM tour_stops")
        lib = scalar("SELECT id FROM leads WHERE name = 'Main Library'")
    admin.post(f"/leads/{lib}/status", data={"status": "replied"})
    admin.post(f"/tours/{tour_id}/stops/{stop_id}/delete", data={"remove_venues": "1"})
    assert _venues(app, tour_id) == ["Main Library"]
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM tour_stops") == 0


def test_stop_form_validation(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    tour_id = make_tour(admin)
    resp = _add_stop(admin, tour_id, place="", categories=[])
    assert resp.status_code == 302
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM tour_stops") == 0
    _add_stop(admin, tour_id, start_date="2027-03-05", end_date="2027-03-01")
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM tour_stops") == 0


def test_any_search_can_be_widened(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)
    resp = admin.post("/find/", data={"location": "New Haven, CT", "radius": "5", "categories": ["library", "senior_living"], "venues": "all"})
    first = int(resp.location.rstrip("/").split("/")[-1])
    admin.post(f"/find/{first}/import", data={"all_new": "1"})
    _fake_map(monkeypatch, WIDE)
    resp = admin.post(f"/find/{first}/wider", data={"radius": "20"})
    second = int(resp.location.rstrip("/").split("/")[-1])
    assert second != first
    with app.app_context():
        assert scalar("SELECT radius_miles FROM searches WHERE id = ?", (second,)) == 20
        new = [r["name"] for r in query("SELECT name FROM search_results WHERE search_id = ? AND lead_id IS NULL "
                                        "AND skip_reason IS NULL", (second,))]
    assert new == ["Elm Assisted Living"]
    assert "Search wider" in admin.get(f"/find/{second}").data.decode()


def test_reach_out_one_venue_type_at_a_time(admin, app, monkeypatch):
    _fake_map(monkeypatch, NEAR)   # Main Library and Sunrise Senior Living, both with an email
    tour_id = make_tour(admin)
    _add_stop(admin, tour_id)
    with app.app_context():
        senior_email = scalar("SELECT id FROM campaigns WHERE category = 'senior_living'")
        sunrise = scalar("SELECT id FROM leads WHERE name = 'Sunrise Senior Living'")
    page = admin.get(f"/tours/{tour_id}/reach-out").data.decode()
    assert "Venue type:" in page and "Retirement &amp; senior living · 1 to email" in page
    page = admin.get(f"/tours/{tour_id}/reach-out?type=senior_living").data.decode()
    ready = page.split("Ready to email")[1].split("Call or use their website")[0]
    assert "Sunrise Senior Living" in ready and "Main Library" not in ready
    # The email written for this type comes first, so it's the one picked.
    first_option = ready.split('<option value="')[1].split('"')[0]
    assert first_option == str(senior_email)
    # Start emailing them; back on the same type, the next type is suggested.
    resp = admin.post("/scheduled/create", data={"ids": [str(sunrise)], "campaign_id": str(senior_email),
                                                 "tour_id": str(tour_id),
                                                 "back": f"/tours/{tour_id}/reach-out?type=senior_living"})
    assert resp.location.endswith(f"/tours/{tour_id}/reach-out?type=senior_living")
    page = admin.get(resp.location).data.decode()
    assert "No retirement &amp; senior living waiting to be emailed" in page
    assert f'href="/tours/{tour_id}/reach-out?type=library">Libraries (1)</a>' in page
    page = admin.get(f"/tours/{tour_id}/reach-out?type=library").data.decode()
    assert "No email is written for libraries yet" in page and "/campaigns/new?category=library" in page
    assert 'value="library" selected' in admin.get("/campaigns/new?category=library").data.decode()
