"""Tours: grouping leads by trip."""
from conftest import make_lead

from crm import sourcing
from crm.db import query, scalar
from test_app import OVERPASS_ELEMENTS


def make_tour(client, name="Spring 2027", **fields):
    data = {"name": name, "start_date": "2027-03-01", "end_date": "2027-03-08", "notes": ""}
    data.update(fields)
    resp = client.post("/tours/new", data=data)
    assert resp.status_code == 302
    return int(resp.location.rstrip("/").split("/")[-1])


def test_create_edit_and_list_tours(admin, app):
    tour_id = make_tour(admin, notes="Stops: Hartford, Providence")
    page = admin.get("/tours/").data.decode()
    assert "Spring 2027" in page and "Mar 1, 2027 – Mar 8, 2027" in page
    # Dates are validated.
    admin.post(f"/tours/{tour_id}/edit", data={"name": "Spring 2027", "start_date": "2027-03-08", "end_date": "2027-03-01"})
    with app.app_context():
        assert scalar("SELECT start_date FROM tours WHERE id = ?", (tour_id,)) == "2027-03-01"
    admin.post(f"/tours/{tour_id}/edit", data={"name": "Spring Tour", "start_date": "", "end_date": ""})
    with app.app_context():
        t = query("SELECT * FROM tours WHERE id = ?", (tour_id,), one=True)
        assert (t["name"], t["start_date"]) == ("Spring Tour", None)
    page = admin.get(f"/leads/?tour={tour_id}").data.decode()
    assert "Spring Tour" in page and "No venues on this tour yet" in page


def test_bulk_add_filter_and_remove(admin, app):
    spring = make_tour(admin, "Spring 2027")
    fall = make_tour(admin, "Fall 2027", start_date="2027-10-01", end_date="2027-10-05")
    a = make_lead(admin, name="Oak High", email="a@oak.org")
    b = make_lead(admin, name="Elm Library", email="b@elm.org")
    c = make_lead(admin, name="Pine Senior Living", email="c@pine.org")
    admin.post("/leads/bulk", data={"ids": [a, b], "action": "tour_add", "tour_id": spring})
    admin.post("/leads/bulk", data={"ids": [b, c], "action": "tour_add", "tour_id": fall})
    admin.post("/leads/bulk", data={"ids": [a], "action": "tour_add", "tour_id": spring})  # no duplicates

    def names(qs):
        page = admin.get("/leads/?" + qs).data.decode()
        return {n for n in ("Oak High", "Elm Library", "Pine Senior Living") if f"<strong>{n}</strong>" in page}

    assert names(f"tour={spring}") == {"Oak High", "Elm Library"}
    assert names(f"tour={fall}") == {"Elm Library", "Pine Senior Living"}  # a lead can be on two tours
    assert names("tour=none") == set()
    page = admin.get("/leads/").data.decode()
    assert "⚑ Spring 2027" in page and "⚑ Fall 2027" in page  # tour tags in the list

    admin.post("/leads/bulk", data={"ids": [b], "action": "tour_remove", "tour_id": spring})
    assert names(f"tour={spring}") == {"Oak High"}
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM leads") == 3  # removing from a tour keeps the lead
        assert scalar("SELECT COUNT(*) FROM activities WHERE kind = 'tour_added'") == 4

    csv = admin.get(f"/leads/export.csv?tour={fall}").data.decode()
    assert "tours" in csv.splitlines()[0] and "Fall 2027" in csv

    # Deleting a tour keeps its leads.
    admin.post(f"/tours/{fall}/delete")
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM leads") == 3
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE tour_id = ?", (fall,)) == 0


def test_lead_page_add_and_remove_tour(admin, app):
    tour_id = make_tour(admin)
    lead_id = make_lead(admin)
    assert "Not on a tour yet" in admin.get(f"/leads/{lead_id}").data.decode()
    admin.post(f"/leads/{lead_id}/tours", data={"tour_id": tour_id})
    assert "⚑ Spring 2027" in admin.get(f"/leads/{lead_id}").data.decode()
    admin.post(f"/leads/{lead_id}/tours/{tour_id}/remove")
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours") == 0


def test_new_lead_can_join_a_tour(admin, app):
    tour_id = make_tour(admin)
    assert 'name="tour_id"' in admin.get(f"/leads/new?tour={tour_id}").data.decode()
    lead_id = make_lead(admin, tour_id=str(tour_id))
    with app.app_context():
        assert scalar("SELECT tour_id FROM lead_tours WHERE lead_id = ?", (lead_id,)) == tour_id


def test_search_for_a_tour_adds_leads_to_it(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: OVERPASS_ELEMENTS)
    spring = make_tour(admin, "Spring 2027")
    fall = make_tour(admin, "Fall 2027")
    resp = admin.post("/find/", data={"location": "New Haven, CT", "radius": "10",
                                      "categories": ["library", "senior_living"], "tour_id": str(spring)})
    search_id = int(resp.location.rstrip("/").split("/")[-1])
    page = admin.get(f"/find/{search_id}").data.decode()
    assert "Spring 2027" in page
    with app.app_context():
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ? ORDER BY id", (search_id,))]
    resp = admin.post(f"/find/{search_id}/import", data={"ids": [str(i) for i in ids[:2]], "tour_id": str(spring)})
    assert f"tour={spring}" in resp.location
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE tour_id = ?", (spring,)) == 2
    # Same places again for another tour: they're already in the CRM, but they join the fall tour too.
    resp = admin.post(f"/find/{search_id}/import", data={"ids": [str(i) for i in ids[:2]], "tour_id": str(fall)})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM leads") == 2
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE tour_id = ?", (fall,)) == 2
    # Without a tour, nothing changes.
    admin.post(f"/find/{search_id}/import", data={"all_new": "1"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours") == 4


def test_existing_database_gets_tours(tmp_path):
    """An install made before tours existed upgrades in place."""
    import sqlite3

    from crm import create_app
    from crm.db import MIGRATION_1

    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(MIGRATION_1)
    conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    conn.execute("INSERT INTO schema_version VALUES (1)")
    conn.execute("INSERT INTO searches (location_query, radius_miles, categories, created_at) VALUES ('X', 5, '[]', 'now')")
    conn.commit()
    conn.close()
    create_app({"TESTING": True, "DATABASE": str(path), "SECRET_KEY": "x", "SCHEDULER_ENABLED": False})
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 2
    assert conn.execute("SELECT tour_id FROM searches").fetchone()[0] is None


def test_select_all_matching_leads_across_pages(admin, app):
    tour_id = make_tour(admin, "Connecticut")
    for i in range(12):
        make_lead(admin, name=f"CT Venue {i:02}", state="CT", email=f"v{i}@ct.org")
    make_lead(admin, name="Boston Venue", state="MA", email="b@ma.org")
    page = admin.get("/leads/?state=CT&per_page=10").data.decode()
    assert "Select all 12 matching venues" in page  # 12 matches, only 10 on this page
    # Only one box ticked, but "all matching" is on: every CT lead (both pages) joins the tour.
    with app.app_context():
        one = scalar("SELECT id FROM leads WHERE state = 'CT' LIMIT 1")
    admin.post("/leads/bulk", data={"ids": [one], "action": "tour_add", "tour_id": tour_id,
                                    "all_matching": "1", "filter_query": "state=CT&per_page=10"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE tour_id = ?", (tour_id,)) == 12
        assert scalar("SELECT COUNT(*) FROM lead_tours lt JOIN leads l ON l.id = lt.lead_id WHERE l.state = 'MA'") == 0
    # Without the flag, only ticked leads are affected.
    admin.post("/leads/bulk", data={"ids": [one], "action": "tour_remove", "tour_id": tour_id,
                                    "filter_query": "state=CT"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE tour_id = ?", (tour_id,)) == 11
