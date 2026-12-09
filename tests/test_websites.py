"""Websites for venues the map lists without one: Wikidata, then a checked web search."""
import pytest

from crm import enrich, sourcing, websites
from crm.db import query
from test_tours import make_tour


@pytest.fixture(autouse=True)
def no_real_searches(monkeypatch):
    """Tests that turn search on fake it; a real request here would spend credits."""
    def refuse(*a, **kw):
        raise AssertionError("tests must not call the real search API")
    monkeypatch.setattr(websites, "search_results", refuse)


class FakeFetcher:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url):
        html = self.pages.get(url)
        return (html, url) if html is not None else None


GUADALUPE = {"name": "Our Lady of Guadalupe Church", "address": "2020 E San Antonio St", "city": "San Jose",
             "state": "CA", "postcode": "95116", "phone": None}


def test_current_wikidata_website_skips_old_ones():
    claims = [
        {"rank": "normal", "mainsnak": {"datavalue": {"value": "http://old.example.org/"}},
         "qualifiers": {"P582": [{}]}},
        {"rank": "normal", "mainsnak": {"datavalue": {"value": "https://sccld.org/"}}},
        {"rank": "preferred", "mainsnak": {"datavalue": {"value": "https://www.sccl.org/"}}},
    ]
    assert websites._current_website(claims) == "https://www.sccl.org/"


def test_a_found_site_must_name_the_venue_and_where_it_is():
    right = "<title>Our Lady of Guadalupe Parish</title><footer>2020 E. San Antonio St, San Jose</footer>"
    elsewhere = "<title>Our Lady of Guadalupe Church</title><footer>415 Mott Ave, Bakersfield, CA 93301</footer>"
    other_church = "<title>St. Maria Goretti</title><footer>2980 Senter Rd, San Jose CA 95111</footer>"
    fetcher = FakeFetcher({"https://olgsj.org/": right, "https://olgbakersfield.org/": elsewhere,
                           "https://smgsj.org/": other_church})
    assert websites.site_is_venue("https://olgsj.org/", GUADALUPE, fetcher)
    assert not websites.site_is_venue("https://olgbakersfield.org/", GUADALUPE, fetcher)   # same name, wrong city
    assert not websites.site_is_venue("https://smgsj.org/", GUADALUPE, fetcher)            # right area, wrong venue
    assert not websites.usable_site("https://www.yelp.com/biz/our-lady-of-guadalupe-san-jose")
    assert not websites.usable_site("https://www.facebook.com/olgsj")
    assert websites.usable_site("https://stmarks.wordpress.com/")


def test_search_tries_results_until_one_checks_out(monkeypatch):
    monkeypatch.setattr(websites, "search_results", lambda q, key, **kw: [
        "https://www.yelp.com/biz/olg", "https://olgbakersfield.org/", "https://olgsj.org/about"])
    fetcher = FakeFetcher({
        "https://olgbakersfield.org/": "<title>Our Lady of Guadalupe</title>415 Mott Ave, Bakersfield",
        "https://olgsj.org/about": "<h1>Our Lady of Guadalupe</h1> 2020 East San Antonio Street, San Jose CA 95116"})
    assert websites.search_website(GUADALUPE, "key", fetcher) == "https://olgsj.org/about"


ELEMENTS = [
    {"type": "way", "id": 21, "center": {"lat": 41.31, "lon": -72.92},
     "tags": {"amenity": "library", "name": "Fair Haven Branch Library", "operator:wikidata": "Q900",
              "addr:city": "New Haven"}},
    {"type": "node", "id": 22, "lat": 41.32, "lon": -72.93,
     "tags": {"amenity": "place_of_worship", "name": "Trinity Church on the Green", "wikidata": "Q901",
              "addr:city": "New Haven"}},
    {"type": "node", "id": 23, "lat": 41.33, "lon": -72.94,
     "tags": {"amenity": "place_of_worship", "name": "Grace Chapel", "addr:street": "Elm Street",
              "addr:city": "New Haven"}},
]


def test_a_search_fills_in_missing_websites_and_reads_them(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS)
    monkeypatch.setattr(websites, "wikidata_websites", lambda qids, *a, **kw: {
        q: url for q, url in {"Q900": "https://nhfpl.org/", "Q901": "https://trinitynewhaven.org/"}.items() if q in qids})
    monkeypatch.setattr(websites, "search_website",
                        lambda place, key, fetcher, **kw: "https://gracechapelnh.org/" if "Grace" in place["name"] else None)
    read = []

    def site(website, *a, **kw):
        read.append(website)
        return {"contacts": [], "contact_form": None, "phone": None}
    monkeypatch.setattr(enrich, "find_site", site)
    app.config["BRAVE_SEARCH_API_KEY"] = "test-key"
    tour_id = make_tour(admin)
    admin.post(f"/tours/{tour_id}/stops", data={"place": "New Haven, CT", "radius": "5", "venues": "all",
                                                 "categories": ["library", "worship"]})
    with app.app_context():
        leads = {r["name"]: r for r in query("SELECT * FROM leads")}
    assert (leads["Fair Haven Branch Library"]["website"], leads["Fair Haven Branch Library"]["website_source"]) == \
        ("https://nhfpl.org/", "library_system")
    assert leads["Trinity Church on the Green"]["website_source"] == "wikidata"
    assert (leads["Grace Chapel"]["website"], leads["Grace Chapel"]["website_source"]) == \
        ("https://gracechapelnh.org/", "web_search")
    assert sorted(read) == ["https://gracechapelnh.org/", "https://nhfpl.org/", "https://trinitynewhaven.org/"]
    # A church with its own website now meets the high-end bar.
    assert leads["Grace Chapel"]["tier"] == "high"
    grace = leads["Grace Chapel"]["id"]
    assert "found by web search" in admin.get(f"/leads/{grace}").data.decode()
    # Typing in a website replaces the badge.
    admin.post(f"/leads/{grace}/edit", data={"name": "Grace Chapel", "category": "worship", "status": "new",
                                             "website": "https://gracenh.org/"})
    with app.app_context():
        assert query("SELECT website_source FROM leads WHERE id = ?", (grace,), one=True)["website_source"] == "manual"
    assert "found by web search" not in admin.get(f"/leads/{grace}").data.decode()


def test_without_a_search_key_only_wikidata_is_used(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS)
    monkeypatch.setattr(websites, "wikidata_websites", lambda qids, *a, **kw: {})
    called = []
    monkeypatch.setattr(websites, "search_website", lambda *a, **kw: called.append(1))
    monkeypatch.setattr(enrich, "find_site", lambda website, *a, **kw: {"contacts": [], "contact_form": None})
    tour_id = make_tour(admin)
    admin.post(f"/tours/{tour_id}/stops", data={"place": "New Haven, CT", "radius": "5", "venues": "all",
                                                 "categories": ["library", "worship"]})
    assert called == []
    with app.app_context():
        assert all(not r["website"] for r in query("SELECT website FROM leads"))


def test_a_place_is_never_web_searched_twice(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS)
    monkeypatch.setattr(websites, "wikidata_websites", lambda qids, *a, **kw: {})
    searched = []

    def search(place, key, fetcher, **kw):
        searched.append(place["name"])
        return "https://gracechapelnh.org/" if "Grace" in place["name"] else None
    monkeypatch.setattr(websites, "search_website", search)
    monkeypatch.setattr(enrich, "find_site", lambda website, *a, **kw: {"contacts": [], "contact_form": None})
    app.config["BRAVE_SEARCH_API_KEY"] = "test-key"
    tour_id = make_tour(admin)
    admin.post(f"/tours/{tour_id}/stops", data={"place": "New Haven, CT", "radius": "5", "venues": "all",
                                                 "categories": ["library", "worship"]})
    assert sorted(searched) == ["Fair Haven Branch Library", "Grace Chapel", "Trinity Church on the Green"]
    with app.app_context():
        stop_id = query("SELECT id FROM tour_stops", one=True)["id"]
        no_site = query("SELECT id FROM leads WHERE COALESCE(website, '') = ''")
    # Searching the stop again, and a bulk "find emails", spend no more searches...
    admin.post(f"/tours/{tour_id}/stops/{stop_id}/again")
    admin.post("/leads/bulk", data={"action": "find_emails", "ids": [str(r["id"]) for r in no_site]})
    assert len(searched) == 3
    with app.app_context():
        # ...and a search that found a website still gives it to the new results.
        assert query("SELECT website FROM search_results WHERE name = 'Grace Chapel' ORDER BY id DESC LIMIT 1",
                     one=True)["website"] == "https://gracechapelnh.org/"
    assert "3</strong> searches used this month" in admin.get("/settings/").data.decode()
