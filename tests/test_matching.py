"""Contacts must belong to the venue they're saved on (cases seen in real San Jose results)."""
from conftest import make_lead

from crm import enrich
from crm.db import execute, query


def _lead(app, lead_id):
    with app.app_context():
        return query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)


def _found(app, lead_id, email, candidates):
    with app.app_context():
        import json
        execute("UPDATE leads SET email = ?, email_status = 'found', email_candidates = ? WHERE id = ?",
                (email, json.dumps(candidates), lead_id))


def test_district_legal_notice_in_the_footer_is_not_the_schools_contact():
    html = """<main><h1>Cesar Chavez Elementary</h1><p>Welcome back!</p></main>
    <footer><p>For questions or complaints, contact: Equity Compliance Officer, Title IX Coordinator
    Dr. Kiela Jimenez, Director of Student Support Services, kiela.jimenez@arusd.org</p>
    <p>Affirmative Action Title IX Coordinator for Employees Stephanie Monroe, Interim Assistant
    Superintendent, (408) 928-6812 or stephanie.monroe@arusd.org</p></footer>"""
    # As one of the district's school pages: the footer is the district's.
    assert enrich.page_contacts(html, "school", "arusd.org", own_words=["cesar", "chavez"], footer_outside=True) == []
    # Even when read without that hint, these are legal-notice contacts: never a main email.
    contacts = enrich.page_contacts(html, "school", "arusd.org")
    assert contacts and all(c["match"] == "avoid" for c in contacts)
    assert enrich.best_usable(contacts) is None


def test_staff_listed_at_another_building_are_dropped():
    html = """<div class="staff"><div class="person"><h3>Renee Abbe</h3><p>Titles: Teacher</p>
      <p>Building: Windmill Springs Elementary School</p><p>Phone Numbers: School: 408-363-5600</p>
      <a href="mailto:renee.abbe@fmsd.org">Email</a></div>
      <div class="person"><h3>Ana Ruiz</h3><p>Titles: Music Teacher</p>
      <p>Building: Santee Elementary School</p><a href="mailto:ana.ruiz@fmsd.org">Email</a></div></div>"""
    contacts = enrich.page_contacts(html, "school", "fmsd.org", own_words=enrich.venue_words("Santee Elementary School"))
    assert [c["email"] for c in contacts] == ["ana.ruiz@fmsd.org"]
    # "Location: Hartford" on a restaurant chain's page is a city, not another venue.
    html = "<p>Location: Hartford</p><p>General Manager</p><a href='mailto:hartford@bearsbbq.com'>Email us</a>"
    assert enrich.page_contacts(html, "restaurant", "bearsbbq.com", own_words=["bear's", "smokehouse"])


def test_website_platform_help_desks_are_ignored():
    html = "<p>Questions about this site? <a href='mailto:help@schoolloop.com'>help@schoolloop.com</a></p>"
    assert enrich.page_contacts(html, "school", "schoolloop.com") == []


class _Redirecting:
    """canoas.sjusd.org now opens galarza.sjusd.org (the school closed)."""
    def get(self, url):
        return ("<h1>Galarza Elementary</h1><a href='mailto:galarza@sjusd.org'>galarza@sjusd.org</a>",
                "https://galarza.sjusd.org/")

    def get_sitemap(self, url):
        return None

    def sitemaps(self, url):
        return []


def test_a_website_that_now_opens_another_venues_site_gives_no_contacts():
    result = enrich.find_site("https://canoas.sjusd.org/", "school", fetcher=_Redirecting(), venue_name="Canoas Elementary")
    assert result["contacts"] == [] and result["moved_to"] == "galarza.sjusd.org"
    # The venue it now opens is fine.
    result = enrich.find_site("https://galarza.sjusd.org/", "school", fetcher=_Redirecting(), venue_name="Galarza Elementary")
    assert [c["email"] for c in result["contacts"]] == ["galarza@sjusd.org"]


def test_an_address_found_for_two_venues_on_different_sites_is_taken_off_both(admin, app):
    teacher = {"email": "renee.abbe@fmsd.org", "name": "Renee Abbe", "role": "Teacher", "match": ""}
    office = {"email": "santee@fmsd.org", "name": "", "role": "", "match": ""}
    santee = make_lead(admin, name="Santee Elementary School", category="school", email="", contact_name="",
                       website="https://santee.fmsd.org/")
    cca = make_lead(admin, name="College Connection Academy", category="school", email="", contact_name="",
                    website="https://cca.fmsd.org/")
    _found(app, santee, "renee.abbe@fmsd.org", [teacher, office])
    _found(app, cca, "renee.abbe@fmsd.org", [teacher])
    with app.app_context():
        assert enrich.flag_shared_contacts() == 2
    s, c = _lead(app, santee), _lead(app, cca)
    assert s["email"] == "santee@fmsd.org"   # switched to the school's own inbox
    assert c["email"] is None and c["email_status"] == "not_found"
    assert "College Connection Academy" in s["email_candidates"]   # the flag says where else it turned up
    page = admin.get(f"/leads/{santee}").data.decode()
    assert "Also found for College Connection Academy" in page


def test_shared_addresses_that_belong_to_both_are_kept(admin, app):
    principal = {"email": "japgar@dcp.org", "name": "Jordan Apgar", "role": "El Camino and El Primero Principal", "match": ""}
    a = make_lead(admin, name="DCP El Primero High School", category="school", email="", contact_name="",
                  website="https://dcp.org/en/dcp-el-primero-high-school/")
    b = make_lead(admin, name="DCP El Camino Middle School", category="school", email="", contact_name="",
                  website="https://dcp.org/en/dcp-el-camino-middle-school/")
    _found(app, a, "japgar@dcp.org", [principal])
    _found(app, b, "japgar@dcp.org", [principal])
    # A library inside a high school, on the school's own site, shares the school's inbox.
    school = make_lead(admin, name="Willow Glen High School", category="school", email="", contact_name="",
                       website="https://wghs.sjusd.org/")
    library = make_lead(admin, name="The Gene and Mickey Long Library", category="library", email="", contact_name="",
                        website="https://wghs.sjusd.org/student-resources/library-media-resources/")
    inbox = {"email": "wgh@sjusd.org", "name": "", "role": "", "match": ""}
    _found(app, school, "wgh@sjusd.org", [inbox])
    _found(app, library, "wgh@sjusd.org", [inbox])
    # Campuses of one school sharing a general inbox.
    c1 = make_lead(admin, name="Hillbrook Upper School", category="school", email="", contact_name="",
                   website="https://www.hillbrook.org/academics/upper-school")
    c2 = make_lead(admin, name="Hillbrook San Jose Campus", category="school", email="", contact_name="",
                   website="https://www.hillbrook.org/uniquely-hillbrook/san-jose-campus")
    general = {"email": "info@hillbrook.org", "name": "", "role": "", "match": ""}
    _found(app, c1, "info@hillbrook.org", [general])
    _found(app, c2, "info@hillbrook.org", [general])
    with app.app_context():
        assert enrich.flag_shared_contacts() == 0
    assert [_lead(app, i)["email"] for i in (a, b, school, library, c1, c2)] == [
        "japgar@dcp.org", "japgar@dcp.org", "wgh@sjusd.org", "wgh@sjusd.org", "info@hillbrook.org", "info@hillbrook.org"]


def test_another_schools_mailbox_stays_with_that_school(admin, app):
    galarza = make_lead(admin, name="Galarza Elementary School", category="school", email="", contact_name="",
                        website="https://galarza.sjusd.org/")
    canoas = make_lead(admin, name="Canoas Elementary", category="school", email="", contact_name="",
                       website="https://canoas.sjusd.org/")
    box = {"email": "galarza@sjusd.org", "name": "", "role": "", "match": ""}
    _found(app, galarza, "galarza@sjusd.org", [box])
    _found(app, canoas, "galarza@sjusd.org", [box])
    with app.app_context():
        enrich.flag_shared_contacts()
    assert _lead(app, galarza)["email"] == "galarza@sjusd.org"
    assert _lead(app, canoas)["email"] is None


def test_typed_in_and_already_emailed_addresses_are_never_removed(admin, app):
    a = make_lead(admin, name="Oak Senior Living", category="senior_living", email="pat@carecorp.com",
                  contact_name="Pat", website="https://oak.carecorp.com/")
    b = make_lead(admin, name="Elm Senior Living", category="senior_living", email="", contact_name="",
                  website="https://elm.carecorp.com/")
    _found(app, b, "pat@carecorp.com", [{"email": "pat@carecorp.com", "name": "Pat", "role": "", "match": ""}])
    with app.app_context():
        execute("UPDATE leads SET email_status = 'confirmed' WHERE id = ?", (a,))
        enrich.flag_shared_contacts()
    assert _lead(app, a)["email"] == "pat@carecorp.com"   # typed in by a person
    assert _lead(app, b)["email"] is None                  # found automatically, also on Oak's record


def test_a_shared_inbox_gets_a_campaign_once(admin, app):
    from crm.outreach import enroll_leads
    a = make_lead(admin, name="Hillbrook Upper School", category="school", email="info@hillbrook.org")
    b = make_lead(admin, name="Hillbrook San Jose Campus", category="school", email="INFO@hillbrook.org")
    with app.app_context():
        campaign = query("SELECT id FROM campaigns c WHERE EXISTS (SELECT 1 FROM campaign_steps s WHERE s.campaign_id = c.id) "
                         "LIMIT 1", one=True)["id"]
        result = enroll_leads([a, b], campaign)
    assert result["enrolled"] == [a]
    assert result["skipped"] == [("Hillbrook San Jose Campus", "same email as Hillbrook Upper School, which is getting these emails")]


def test_looking_again_after_a_website_moved_removes_the_old_email(admin, app):
    canoas = make_lead(admin, name="Canoas Elementary", category="school", email="", contact_name="",
                       website="https://canoas.sjusd.org/")
    _found(app, canoas, "galarza@sjusd.org", [{"email": "galarza@sjusd.org", "name": "", "role": "", "match": ""}])
    with app.app_context():
        enrich.apply_candidates(canoas, [], moved_to="galarza.sjusd.org")
    lead = _lead(app, canoas)
    assert lead["email"] is None and lead["email_status"] == "not_found"
    page = admin.get(f"/leads/{canoas}").data.decode()
    assert "may have closed or merged" in page


class _CitySite:
    """A senior center's page on the city's website is gone; the city's homepage lists departments."""
    def get(self, url):
        if url.rstrip("/").endswith("santaclaraca.gov"):
            return ("<h1>City of Santa Clara</h1><p>Silicon Valley Power: info@siliconvalleypower.com</p>"
                    "<p>Police: police@santaclaraca.gov</p>"
                    "<p>Santa Clara Senior Center front desk: seniorcenter@santaclaraca.gov</p>", url)
        return None

    def get_sitemap(self, url):
        return None

    def sitemaps(self, url):
        return []


def test_a_city_homepage_only_counts_where_it_names_the_venue():
    result = enrich.find_site("http://santaclaraca.gov/residents/senior-center", "senior_living",
                              fetcher=_CitySite(), venue_name="Santa Clara Senior Center")
    assert [c["email"] for c in result["contacts"]] == ["seniorcenter@santaclaraca.gov"]


def test_one_page_of_a_town_site_is_the_venues_section():
    assert enrich.distinctive_words("Hamden High School", "hamden.org") == ["high", "school"]
    assert enrich.distinctive_words("Galarza Elementary", "sjusd.org") == ["galarza"]


def test_which_domains_are_the_venues_own():
    assert enrich.owns_domain("Scott's Jamaican Bakery", "scottsjamaicanbakery.com")
    assert enrich.owns_domain("Hamden Public Library", "hamdenlibrary.org")
    assert not enrich.owns_domain("Santa Clara Senior Center", "santaclaraca.gov")
    assert not enrich.owns_domain("Hamden High School", "hamden.org")
    assert not enrich.owns_domain("Apple Rehab Shelton Lakes", "apple-rehab.com")
