"""Skipping unlikely venues, and the stronger website reader."""
import json

from crm import enrich, sourcing
from crm.db import query, scalar
from crm.venue_rules import skip_reason
from test_app import PagesFetcher


def test_skip_rules_cover_every_venue_type():
    assert skip_reason("Home Instead", "senior_living", {}) == "Home-care agency or office (no residents)"
    assert skip_reason("Visiting Angels", "senior_living", {"social_facility": "outreach"})
    assert skip_reason("Seacrest Retirement Village", "senior_living", {}) is None
    assert skip_reason("Elm Driving School", "school", {}) and skip_reason("Bright Horizons Day Care", "school", {})
    assert skip_reason("Hillhouse High School", "school", {}) is None
    assert skip_reason("St. Peter's School", "school", {}) is None  # "pet" only as a whole word
    assert skip_reason("Starbucks", "cafe", {}) and skip_reason("Some Cafe", "cafe", {"brand": "Peet's"})
    assert skip_reason("Elm City Bistro", "restaurant", {}) is None
    assert skip_reason("Medical Library", "library", {}) and skip_reason("Hamden Public Library", "library", {}) is None
    assert skip_reason("Riverside Funeral Chapel", "worship", {})
    assert skip_reason("Oak Apartments Clubhouse", "community_center", {})
    assert skip_reason("Hampton Inn", "event_venue", {}) and skip_reason("The Lace Factory", "event_venue", {}) is None
    assert skip_reason("Anything", "library", {"access": "private"}) == "Private, no public access"
    assert skip_reason("Old Mill School (historical)", "school", {}) == "Closed or historical"


ELEMENTS = [
    {"type": "node", "id": 1, "lat": 41.31, "lon": -72.92,
     "tags": {"amenity": "nursing_home", "name": "Seacrest Village", "website": "seacrest.example"}},
    {"type": "node", "id": 2, "lat": 41.31, "lon": -72.92,
     "tags": {"social_facility": "outreach", "social_facility:for": "senior", "name": "Home Instead",
              "website": "homeinstead.example"}},
]


def test_search_hides_skipped_places_but_keeps_them(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS)
    looked_up = []
    monkeypatch.setattr(enrich, "find_site", lambda website, *a, **kw: looked_up.append(website) or {"contacts": [], "contact_form": None})
    resp = admin.post("/find/", data={"location": "New Haven", "radius": "5", "categories": ["senior_living"], "venues": "all"})
    search_id = int(resp.location.rstrip("/").split("/")[-1])
    assert looked_up == ["https://seacrest.example"]  # skipped places aren't looked up
    page = admin.get(f"/find/{search_id}").data.decode()
    assert "Seacrest Village" in page and "<strong>Home Instead</strong>" not in page
    assert "Skipped <strong>1</strong> place" in page and "home-care agency" in page
    skipped = admin.get(f"/find/{search_id}?show=skipped").data.decode()
    assert "<strong>Home Instead</strong>" in skipped and "Seacrest Village" not in skipped
    with app.app_context():
        assert scalar("SELECT result_count FROM searches WHERE id = ?", (search_id,)) == 1
        hid = scalar("SELECT id FROM search_results WHERE name = 'Home Instead'")
    # "Add all new" leaves skipped places out; you can still add one on purpose.
    admin.post(f"/find/{search_id}/import", data={"all_new": "1"})
    with app.app_context():
        assert [r["name"] for r in query("SELECT name FROM leads")] == ["Seacrest Village"]
    admin.post(f"/find/{search_id}/import", data={"ids": [str(hid)]})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM leads") == 2


class PdfFetcher(PagesFetcher):
    def __init__(self, pages, pdfs):
        super().__init__(pages)
        self.pdfs = pdfs

    def get_pdf(self, url):
        return self.pdfs.get(url)


def _pdf_with_text(lines):
    """A tiny real PDF containing these lines."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    import io

    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    ops = "BT /F1 11 Tf 50 750 Td 14 TL " + " ".join(f"({l}) Tj T*" for l in lines) + " ET"
    stream = DecodedStreamObject()
    stream.set_data(ops.encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_reads_staff_list_pdfs(app):
    pdf = _pdf_with_text(["Faculty and Staff 2026", "John Smith, Principal, jsmith@elm.org",
                          "Maria Lopez, Choir Director, mlopez@elm.org"])
    fetcher = PdfFetcher({"https://elm.org": '<a href="/files/staff-directory.pdf">Staff Directory (PDF)</a>'},
                         {"https://elm.org/files/staff-directory.pdf": pdf})
    contacts = enrich.find_contacts("elm.org", category="school", fetcher=fetcher)
    assert contacts[0]["email"] == "mlopez@elm.org" and contacts[0]["match"] == "best"


def test_district_directory_only_counts_people_at_this_school(app):
    fetcher = PagesFetcher({
        "https://fairhaven.org": '<a href="https://www.nhps.net/staff-directory">District staff directory</a>',
        "https://www.nhps.net/staff-directory": (
            "<table><tr><td>Ann Lee</td><td>Choir Director, Hillhouse High</td><td>alee@nhps.net</td></tr>"
            "<tr><td>Bo Diaz</td><td>Music Teacher, Fair Haven School</td><td>bdiaz@nhps.net</td></tr></table>"),
    })
    contacts = enrich.find_contacts("fairhaven.org", category="school", fetcher=fetcher, venue_name="Fair Haven School")
    assert [c["email"] for c in contacts] == ["bdiaz@nhps.net"]


def test_school_inside_district_site_ignores_other_schools(app):
    fetcher = PagesFetcher({
        "https://www.nhps.net/king": '<a href="/directory">Staff Directory</a> office: king@nhps.net',
        "https://www.nhps.net/directory": (
            "<table><tr><td>Ann Lee</td><td>Choir Director, Hillhouse High</td><td>alee@nhps.net</td></tr>"
            "<tr><td>Cy Park</td><td>Music Teacher, King/Robinson</td><td>cpark@nhps.net</td></tr></table>"),
    })
    emails = [c["email"] for c in enrich.find_contacts("https://www.nhps.net/king", "school", fetcher=fetcher,
                                                       venue_name="King/Robinson Interdistrict Magnet School")]
    assert "cpark@nhps.net" in emails and "alee@nhps.net" not in emails


class FakeRenderer:
    def __init__(self, pages):
        self.pages = {u.rstrip("/"): (html, u) for u, html in pages.items()}
        self.opened = []

    def get(self, url):
        self.opened.append(url.rstrip("/"))
        return self.pages.get(url.rstrip("/"))


def test_browser_fallback_for_javascript_directories(app):
    static = PagesFetcher({"https://oak.org": '<a href="/staff">Staff</a>', "https://oak.org/staff": "<div id=app></div>"})
    renderer = FakeRenderer({"https://oak.org/staff": "<tr><td>Maria Lopez</td><td>Choir Director</td><td>mlopez@oak.org</td></tr>"})
    contacts = enrich.find_contacts("oak.org", "school", fetcher=static, renderer=renderer)
    assert contacts[0]["email"] == "mlopez@oak.org" and "https://oak.org/staff" in renderer.opened
    # Nothing is rendered when the normal pages already found the right person.
    renderer2 = FakeRenderer({})
    found = PagesFetcher({"https://oak.org": "<div><p>Maria Lopez</p><p>Choir Director</p><p>mlopez@oak.org</p></div>"})
    enrich.find_contacts("oak.org", "school", fetcher=found, renderer=renderer2)
    assert renderer2.opened == []


def test_notes_contact_forms(app):
    fetcher = PagesFetcher({"https://pine.org": '<a href="/contact-us">Contact</a><form role="search"><input name=q></form>',
                            "https://pine.org/contact-us": '<form><input name=name><textarea name=msg></textarea></form>'})
    result = enrich.find_site("pine.org", "senior_living", fetcher=fetcher)
    assert result["contact_form"] == "https://pine.org/contact-us" and result["contacts"] == []


def test_closer_look_pass_upgrades_weak_results(admin, app, monkeypatch):
    app.config["RENDER_PAGES"] = True
    monkeypatch.setattr(enrich._Renderer, "available", staticmethod(lambda: True))
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS[:1])
    calls = []

    def fake_lookup(website, category=None, user_agent=None, render=False, venue_name=None):
        calls.append(render)
        if render:
            return {"contacts": [{"email": "lpark@seacrest.example", "name": "Linda Park",
                                  "role": "Life Enrichment Director", "match": "best"}], "contact_form": None}
        return {"contacts": [{"email": "info@seacrest.example", "name": "", "role": "", "match": ""}],
                "contact_form": "https://seacrest.example/contact"}

    monkeypatch.setattr(enrich, "lookup", fake_lookup)
    resp = admin.post("/find/", data={"location": "New Haven", "radius": "5", "categories": ["senior_living"], "venues": "all"})
    search_id = int(resp.location.rstrip("/").split("/")[-1])
    assert calls == [False, True]  # quick pass, then a closer look because nobody matched
    with app.app_context():
        r = query("SELECT * FROM search_results WHERE search_id = ?", (search_id,), one=True)
        s = query("SELECT * FROM searches WHERE id = ?", (search_id,), one=True)
    assert r["lookup_status"] == "done" and json.loads(r["email_candidates"])[0]["email"] == "lpark@seacrest.example"
    assert r["contact_form_url"] == "https://seacrest.example/contact"  # kept from the quick pass
    assert (s["emails_checked"], s["emails_total"], s["status"]) == (2, 2, "done")


def test_closer_look_updates_a_lead_added_meanwhile(admin, app, monkeypatch):
    app.config["RENDER_PAGES"] = True
    monkeypatch.setattr(enrich._Renderer, "available", staticmethod(lambda: True))
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: ELEMENTS[:1])
    monkeypatch.setattr(enrich, "lookup", lambda *a, **kw: {"contacts": [], "contact_form": None})
    resp = admin.post("/find/", data={"location": "New Haven", "radius": "5", "categories": ["senior_living"], "venues": "all"})
    search_id = int(resp.location.rstrip("/").split("/")[-1])
    with app.app_context():
        rid = scalar("SELECT id FROM search_results WHERE search_id = ?", (search_id,))
    admin.post(f"/find/{search_id}/import", data={"ids": [str(rid)]})
    # Now the closer look finds someone (as if it finished after the lead was added).
    monkeypatch.setattr(enrich, "lookup", lambda website, category=None, user_agent=None, render=False, venue_name=None:
                        {"contacts": [{"email": "lpark@seacrest.example", "name": "Linda Park", "role": "Director",
                                       "match": "best"}] if render else [], "contact_form": None})
    with app.app_context():
        from crm.db import execute
        execute("UPDATE search_results SET lookup_status = NULL WHERE id = ?", (rid,))
        execute("UPDATE leads SET email_candidates = NULL, email_status = 'missing'")
        sourcing.find_result_emails(search_id)
        assert scalar("SELECT email FROM leads") == "lpark@seacrest.example"


def test_duplicate_map_entries_are_merged():
    elements = [
        {"type": "way", "id": 1, "center": {"lat": 41.3226, "lon": -72.9064},
         "tags": {"amenity": "school", "name": "Wilbur Cross High School"}},
        {"type": "relation", "id": 2, "center": {"lat": 41.3247, "lon": -72.9080},
         "tags": {"amenity": "school", "name": "Wilbur Cross High School", "phone": "203-555-0100", "website": "wc.org"}},
        {"type": "node", "id": 3, "lat": 41.50, "lon": -72.70,  # same name, far away: a different school
         "tags": {"amenity": "school", "name": "Wilbur Cross High School"}},
    ]
    places = sourcing.parse_elements(elements, 41.32, -72.91, ["school"])
    shown = [p for p in places if not p["skip_reason"]]
    assert len(shown) == 2
    assert shown[0]["phone"] == "203-555-0100" and shown[0]["website"] == "https://wc.org"
    assert [p["skip_reason"] for p in places if p["skip_reason"]] == ["Listed twice on the map"]


def test_more_non_k12_and_campus_places_are_skipped():
    assert skip_reason("Yale School of Medicine (Cedarhurst)", "school", {})
    assert skip_reason("New Haven County Fire School", "school", {})
    assert skip_reason("University High School of Science and Engineering", "school", {}) is None
    assert skip_reason("Hartford Magnet Trinity College Academy", "school", {}) is None
    assert skip_reason("Beinecke Rare Book and Manuscript Library", "library", {})
    assert skip_reason("Bass Library", "library", {"operator": "Yale University"})
    assert skip_reason("Hamden Public Library", "library", {"operator": "Town of Hamden"}) is None
