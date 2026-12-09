"""Finding addresses that sites hide or don't link to: protected emails, sitemaps,
common pages, junk filtering, phone numbers and the right contact form."""
from crm import enrich
from test_app import PagesFetcher


def _cf(email, key=0x42):
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in email)


class SitemapFetcher(PagesFetcher):
    def __init__(self, pages, sitemaps):
        super().__init__(pages)
        self.maps = sitemaps

    def get_sitemap(self, url):
        return self.maps.get(url)


def test_cloudflare_protected_addresses_are_decoded():
    html = (f'<p>Events: Dana Cole, Events Coordinator '
            f'<a href="/cdn-cgi/l/email-protection#{_cf("dcole@hall.org")}">'
            f'<span class="__cf_email__" data-cfemail="{_cf("dcole@hall.org")}">[email&#160;protected]</span></a></p>')
    contacts = enrich.page_contacts(html, "event_venue", "hall.org")
    assert contacts[0]["email"] == "dcole@hall.org" and contacts[0]["name"] == "Dana Cole"


def test_junk_addresses_are_ignored():
    html = ('<script>dsn="e081c35a018348d18e09ed427bf39b65@o462166.ingest.sentry.io"</script>'
            '<p>user@domain.com jobs@cafe.com hr@cafe.com hello@cafe.com</p>')
    assert enrich.extract_emails(html) == ["hello@cafe.com"]


def test_sitemap_finds_pages_a_javascript_menu_hides():
    fetcher = SitemapFetcher(
        {"https://bistro.com": "<div id=app></div>",
         "https://bistro.com/pages/private-events": '<p>Private events: <a href="mailto:events@bistro.com">email us</a></p>'},
        {"https://bistro.com/sitemap.xml": '<sitemapindex><sitemap><loc>https://bistro.com/sitemap_pages_1.xml</loc></sitemap>'
                                           '<sitemap><loc>https://bistro.com/sitemap_products_1.xml</loc></sitemap></sitemapindex>',
         "https://bistro.com/sitemap_pages_1.xml": '<urlset><url><loc>https://bistro.com/pages/menu</loc></url>'
                                                   '<url><loc>https://bistro.com/pages/private-events</loc></url></urlset>'})
    found = enrich.find_site("bistro.com", "restaurant", fetcher=fetcher, venue_name="Bistro")
    assert found["contacts"][0]["email"] == "events@bistro.com"
    assert "https://bistro.com/pages/menu" not in fetcher.fetched


def test_common_pages_are_tried_when_nothing_is_linked():
    fetcher = PagesFetcher({
        "https://cafe.com": "<p>Welcome</p>",
        "https://cafe.com/contact": '<p>Write to <a href="mailto:hello@cafe.com">hello@cafe.com</a></p>',
    })
    found = enrich.find_site("cafe.com", "cafe", fetcher=fetcher)
    assert [c["email"] for c in found["contacts"]] == ["hello@cafe.com"]


def test_deep_contact_page_is_read_but_single_events_are_not():
    html = '<a href="/about-us/contact-us/">Contact</a> <a href="/events/gingerbread-party">Gingerbread party</a>'
    links = enrich.contact_links(html, "https://lib.org/", "library")
    assert links == ["https://lib.org/about-us/contact-us/"]


def test_branch_falls_back_to_the_organizations_general_mailbox():
    fetcher = PagesFetcher({
        "https://lib.org/branches/park": '<p>Park Branch</p> <a href="/contact-us">Contact us</a>',
        "https://lib.org/contact-us": '<p>contactus@lib.org</p> <p>Jane Roe, Director jroe@lib.org</p>',
    })
    found = enrich.find_site("https://lib.org/branches/park", "library", fetcher=fetcher, venue_name="Park Branch Library")
    assert [c["email"] for c in found["contacts"]] == ["contactus@lib.org"]


def test_other_hosts_on_the_same_domain_count_as_outside():
    fetcher = PagesFetcher({
        "https://norris.town.org": '<a href="https://www.town.org/staff">Staff</a>',
        "https://www.town.org/staff": '<p>Pat Bell, Teacher, Smith School pbell@town.org</p>',
    })
    found = enrich.find_site("https://norris.town.org", "school", fetcher=fetcher, venue_name="Anna E. Norris School")
    assert found["contacts"] == []


def test_contact_form_prefers_contact_pages_and_skips_job_applications():
    form = '<form><textarea name=msg></textarea></form>'
    fetcher = PagesFetcher({
        "https://cafe.com": '<a href="/pages/apply">Work with us</a> <a href="/pages/get-in-touch">Get in touch</a>',
        "https://cafe.com/pages/apply": form,
        "https://cafe.com/pages/get-in-touch": form,
    })
    assert enrich.find_site("cafe.com", "cafe", fetcher=fetcher)["contact_form"] == "https://cafe.com/pages/get-in-touch"


def test_phone_numbers_come_from_the_site_but_not_fax():
    html = ('<a href="tel:+18605551234">Call us</a> <p>Phone: (860) 555-1234</p> <p>Fax: 860-555-9999</p>'
            '<script type="application/ld+json">{"telephone": "860.555.1234"}</script>')
    phones = enrich.page_phones(html)
    assert "(860) 555-9999" not in phones and max(phones, key=phones.get) == "(860) 555-1234"
    fetcher = PagesFetcher({"https://cafe.com": html})
    assert enrich.find_site("cafe.com", "cafe", fetcher=fetcher)["phone"] == "(860) 555-1234"


def test_site_found_without_www_and_after_a_moved_page():
    fetcher = PagesFetcher({"https://grill.com": '<p>events@grill.com</p>'})
    assert enrich.find_site("https://www.grill.com/hartford.htm", "restaurant", fetcher=fetcher)["contacts"][0]["email"] == "events@grill.com"


def test_search_saves_a_phone_from_the_website(admin, app, monkeypatch):
    from crm import sourcing
    from crm.db import scalar
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3, -72.9, "New Haven"))
    monkeypatch.setattr(sourcing, "overpass", lambda q, **kw: [{"type": "node", "id": 7, "lat": 41.3, "lon": -72.9,
                                                        "tags": {"amenity": "cafe", "name": "Elm Cafe", "website": "elm.example"}}])
    monkeypatch.setattr(enrich, "find_site", lambda *a, **kw: {"contacts": [], "contact_form": None, "phone": "(203) 555-0100"})
    resp = admin.post("/find/", data={"location": "New Haven", "radius": "5", "categories": ["cafe"], "venues": "all"})
    search_id = int(resp.location.rstrip("/").split("/")[-1])
    admin.post(f"/find/{search_id}/import", data={"all_new": "1"})
    with app.app_context():
        assert scalar("SELECT phone FROM leads WHERE name = 'Elm Cafe'") == "(203) 555-0100"


def test_people_named_without_an_email_are_kept_to_ask_for():
    fetcher = PagesFetcher({
        "https://oakschool.org": '<a href="/staff">Staff</a>',
        "https://oakschool.org/staff": (
            '<div><h3>Chrissy Whalen</h3><p>Vocal Music Teacher</p></div>'
            '<div><p>Tom Reed, Principal treed@oakschool.org</p></div>'
            '<div><p>Ann Cole, Librarian acole@oakschool.org</p></div>'
            '<div><p>Main office: info@oakschool.org</p></div>'),
    })
    found = enrich.find_site("oakschool.org", "school", fetcher=fetcher, venue_name="Oak School")
    assert found["people"] == [{"name": "Chrissy Whalen", "role": "Vocal Music Teacher",
                                "likely_email": "cwhalen@oakschool.org"}]  # format learned from treed@, acole@


def test_no_people_or_guesses_when_the_right_person_has_an_email():
    fetcher = PagesFetcher({"https://oakschool.org": '<p>Choir Director: Ms. Rivera, arivera@oakschool.org</p>'
                                                   '<p>Chrissy Whalen</p><p>Vocal Music Teacher</p>'})
    found = enrich.find_site("oakschool.org", "school", fetcher=fetcher)
    assert found["contacts"][0]["match"] == "best" and found["people"] == []


def test_email_format_needs_two_examples():
    contacts = [{"email": "treed@oak.org", "name": "Tom Reed"}]
    assert enrich.email_format(contacts, "oak.org") is None
    contacts.append({"email": "acole@oak.org", "name": "Ms. Ann Cole"})
    assert enrich.email_format(contacts, "oak.org") == "flast"
    assert enrich.email_format([{"email": "jennifer_obrien@w.org", "name": "Jennifer OBrien"}], "w.org") == "first_last"


def test_forward_to_merge_field(admin, app):
    from conftest import make_lead
    from crm.db import execute, query
    from crm.mailer import merge_context, render
    lead_id = make_lead(admin, name="Oak School", category="school", email="office@oak.org", contact_name="")
    with app.app_context():
        lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
        assert render("Hi there. {{forward_to}}", merge_context(lead)) == "Hi there. "
        execute("UPDATE leads SET people = ? WHERE id = ?",
                ('[{"name": "Chrissy Whalen", "role": "Vocal Music Teacher", "likely_email": ""}]', lead_id))
        lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
        assert render("{{forward_to}}", merge_context(lead)) == \
            "Could you pass this along to Chrissy Whalen, your vocal music teacher?"


def test_web_designer_addresses_in_the_footer_are_ignored():
    html = ('<p>Main office: <a href="mailto:office@hsc.org">office@hsc.org</a></p>'
            '<footer>Website by Studio SG · <a href="mailto:feedback@studiosg.com">feedback@studiosg.com</a></footer>')
    assert [c["email"] for c in enrich.page_contacts(html, "school", "hsc.org")] == ["office@hsc.org"]


class RedirectingFetcher(PagesFetcher):
    def get(self, url):
        self.fetched.append(url)
        if url.rstrip("/") == "https://oldschool.org":
            return ('<p>Shop the sale! feedback@shop.com</p>', "https://www.shop.com/")
        return super().get(url)


def test_a_lapsed_domain_that_now_redirects_elsewhere_is_ignored():
    fetcher = RedirectingFetcher({})
    found = enrich.find_site("oldschool.org", "school", fetcher=fetcher, venue_name="High School in the Community")
    assert found["contacts"] == [] and found["phone"] is None
