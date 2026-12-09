"""Searches that find emails in the same step, and adding leads to tours by location."""
import json

from conftest import make_lead

from crm import enrich, sourcing
from crm.db import execute, query, scalar
from test_app import OVERPASS_ELEMENTS
from test_tours import make_tour

CHOIR = [{"email": "mlopez@mainlib.org", "name": "Maria Lopez", "role": "Programming Librarian", "match": "best"},
         {"email": "info@mainlib.org", "name": "", "role": "", "match": ""}]


def _search(admin, monkeypatch, contacts=CHOIR, **extra):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: OVERPASS_ELEMENTS)
    seen = []

    def fake_find(website, *args, **kwargs):
        seen.append(website)
        return {"contacts": contacts if "mainlib" in website else [],
                "contact_form": "https://mainlib.org/contact" if "mainlib" in website else None}

    monkeypatch.setattr(enrich, "find_site", fake_find)
    data = {"location": "New Haven, CT", "radius": "10", "categories": ["library", "senior_living"], "venues": "all", **extra}
    resp = admin.post("/find/", data=data)
    return int(resp.location.rstrip("/").split("/")[-1]), seen


def test_search_finds_emails_before_anything_is_added(admin, app, monkeypatch):
    search_id, seen = _search(admin, monkeypatch)
    assert seen == ["https://mainlib.org"]  # only places with a website are read
    with app.app_context():
        s = query("SELECT * FROM searches WHERE id = ?", (search_id,), one=True)
        assert (s["status"], s["emails_total"], s["emails_checked"]) == ("done", 1, 1)
        lib = query("SELECT * FROM search_results WHERE name = 'Main Library'", one=True)
        assert json.loads(lib["email_candidates"])[0]["email"] == "mlopez@mainlib.org"
        assert scalar("SELECT COUNT(*) FROM leads") == 0  # nothing added yet
    page = admin.get(f"/find/{search_id}").data.decode()
    assert "mlopez@mainlib.org" in page and "Maria Lopez, Programming Librarian" in page
    assert "+1 more found on their site" in page and "Right person" in page
    assert "No website: call or visit" in page  # Elm has no website
    email_only = admin.get(f"/find/{search_id}?show=email").data.decode()
    assert "Main Library" in email_only and "Sunrise Senior Living" in email_only  # map email counts
    assert "Elm Assisted Living" not in email_only


def test_adding_results_copies_found_contacts(admin, app, monkeypatch):
    search_id, _ = _search(admin, monkeypatch)
    with app.app_context():
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ?", (search_id,))]
    admin.post(f"/find/{search_id}/import", data={"ids": [str(i) for i in ids], "owner_id": "me"})
    with app.app_context():
        leads = {r["name"]: r for r in query("SELECT * FROM leads")}
    lib = leads["Main Library"]
    assert (lib["email"], lib["contact_name"], lib["email_status"]) == ("mlopez@mainlib.org", "Maria Lopez", "found")
    assert len(json.loads(lib["email_candidates"])) == 2  # the alternative is kept
    assert leads["Sunrise Senior Living"]["email"] == "info@sunrise.example"  # map email kept
    assert leads["Elm Assisted Living"]["email_status"] == "not_found"
    page = admin.get("/leads/").data.decode()
    assert "+1 other contact" in page and "Maria Lopez, Programming Librarian" in page


def test_places_added_while_lookup_runs_get_emails_afterwards(admin, app, monkeypatch):
    search_id, _ = _search(admin, monkeypatch)
    with app.app_context():
        # Pretend the lookup hadn't reached Main Library yet when someone added it.
        execute("UPDATE search_results SET lookup_status = 'pending', email_candidates = NULL WHERE search_id = ?", (search_id,))
        lib_id = scalar("SELECT id FROM search_results WHERE name = 'Main Library'")
    admin.post(f"/find/{search_id}/import", data={"ids": [str(lib_id)]})
    with app.app_context():
        assert scalar("SELECT email FROM leads WHERE name = 'Main Library'") is None
        execute("UPDATE search_results SET lookup_status = NULL WHERE search_id = ?", (search_id,))
        sourcing.find_result_emails(search_id)
        assert scalar("SELECT email FROM leads WHERE name = 'Main Library'") == "mlopez@mainlib.org"


def test_add_by_location_near_a_place(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    tour_id = make_tour(admin, "Connecticut")
    near = make_lead(admin, name="Close School", city="")  # no city on file: still found by distance
    far = make_lead(admin, name="Boston Library", city="Boston", state="MA")
    with app.app_context():
        execute("UPDATE leads SET lat = 41.31, lon = -72.92 WHERE id = ?", (near,))
        execute("UPDATE leads SET lat = 42.36, lon = -71.06 WHERE id = ?", (far,))
    page = admin.get(f"/tours/{tour_id}/add-by-location?preview=1&mode=near&place=New+Haven&miles=10").data.decode()
    assert "Close School" in page and "Boston Library" not in page and "Add 1 to" in page
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours") == 0  # preview adds nothing
    admin.post(f"/tours/{tour_id}/add-by-location", data={"mode": "near", "place": "New Haven", "miles": "10"})
    with app.app_context():
        assert [r["lead_id"] for r in query("SELECT lead_id FROM lead_tours WHERE tour_id = ?", (tour_id,))] == [near]


def test_add_by_location_state_search_and_untoured(admin, app, monkeypatch):
    ct = make_tour(admin, "Connecticut")
    other = make_tour(admin, "Fall")
    a = make_lead(admin, name="Hamden Library", city="Hamden", state="CT")
    b = make_lead(admin, name="New Haven School", city="New Haven", state="Connecticut")
    c = make_lead(admin, name="Providence Center", city="Providence", state="RI")
    admin.post("/leads/bulk", data={"ids": [b], "action": "tour_add", "tour_id": other})
    # "Connecticut" matches both CT and Connecticut.
    admin.post(f"/tours/{ct}/add-by-location", data={"mode": "place", "state": "connecticut", "only_untoured": "1"})
    with app.app_context():
        assert {r["lead_id"] for r in query("SELECT lead_id FROM lead_tours WHERE tour_id = ?", (ct,))} == {a}
    admin.post(f"/tours/{ct}/add-by-location", data={"mode": "place", "city": "new haven"})
    with app.app_context():
        assert {r["lead_id"] for r in query("SELECT lead_id FROM lead_tours WHERE tour_id = ?", (ct,))} == {a, b}
    # Nothing chosen: nothing added.
    admin.post(f"/tours/{ct}/add-by-location", data={"mode": "place"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE tour_id = ?", (ct,)) == 2
        assert c not in {r["lead_id"] for r in query("SELECT lead_id FROM lead_tours")}


def test_add_by_location_from_a_search(admin, app, monkeypatch):
    search_id, _ = _search(admin, monkeypatch)
    tour_id = make_tour(admin, "Connecticut")
    with app.app_context():
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ?", (search_id,))]
    admin.post(f"/find/{search_id}/import", data={"ids": [str(i) for i in ids]})
    make_lead(admin, name="Unrelated")
    admin.post(f"/tours/{tour_id}/add-by-location", data={"mode": "search", "search_id": str(search_id)})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM lead_tours WHERE tour_id = ?", (tour_id,)) == 3


def test_real_finder_works_in_background_threads(admin, app, monkeypatch):
    """The lookup runs in worker threads without the app; the real finder must cope (no faking find_contacts)."""
    from test_app import FakeFetcher

    pages = FakeFetcher.pages
    monkeypatch.setattr(enrich._Fetcher, "get", lambda self, url: pages.get(url.rstrip("/")))
    with app.app_context():
        result = sourcing.ThreadPoolExecutor(1).submit(enrich.lookup, "www.oakschool.org", "school").result()["contacts"]
    assert result and result[0]["email"] in ("events@oakschool.org", "frontoffice@oakschool.org")


def test_places_already_in_crm_are_not_looked_up_again(admin, app, monkeypatch):
    search_id, seen = _search(admin, monkeypatch)
    with app.app_context():
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ?", (search_id,))]
    admin.post(f"/find/{search_id}/import", data={"ids": [str(i) for i in ids]})
    second, seen_again = _search(admin, monkeypatch)
    assert seen_again == []  # Main Library's site was already read for the first search
    page = admin.get(f"/find/{second}").data.decode()
    assert "mlopez@mainlib.org" in page  # ...and what was found then still shows
