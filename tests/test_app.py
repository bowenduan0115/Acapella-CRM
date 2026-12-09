"""End-to-end tests: run with `pytest` from the project folder."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from conftest import make_lead

from crm import enrich, sourcing
from crm.db import query, scalar
from crm.inbox import handle_raw_message
from crm.mailer import merge_context, render, unsubscribe_token
from crm.outreach import enroll_leads, process_due



def _next_tuesday_afternoon():
    """The next Tuesday at 20:00 UTC (3–4pm New York) — inside the default send window."""
    now = datetime.now(timezone.utc)
    days = (1 - now.weekday()) % 7 or 7
    return (now + timedelta(days=days)).replace(hour=20, minute=0, second=0, microsecond=0)


TUESDAY_3PM = _next_tuesday_afternoon()


# --- Accounts -----------------------------------------------------------------

def test_first_run_redirects_to_setup(client):
    assert client.get("/").location.endswith("/setup")


def test_setup_creates_admin_and_starter_campaigns(admin, db):
    assert scalar("SELECT role FROM users") == "admin"
    assert scalar("SELECT COUNT(*) FROM campaigns") == 3
    assert admin.get("/").status_code == 200


def test_members_and_permissions(admin, app):
    resp = admin.post("/settings/members/add", data={"name": "Ben Bass", "email": "ben@example.edu", "role": "member"},
                      follow_redirects=True)
    text = resp.data.decode()
    password = text.split("temporary password: ")[1].split()[0]
    member = app.test_client()
    assert member.post("/login", data={"email": "ben@example.edu", "password": password}).status_code == 302
    assert member.get("/leads/").status_code == 200
    assert member.get("/settings/").status_code == 403  # members can't change settings


def test_wrong_password_rejected(admin, app):
    other = app.test_client()
    resp = other.post("/login", data={"email": "ada@example.edu", "password": "nope"})
    assert b"don&#39;t match" in resp.data or b"don't match" in resp.data


# --- Sourcing -------------------------------------------------------------------

OVERPASS_ELEMENTS = [
    {"type": "node", "id": 1, "lat": 41.31, "lon": -72.92,
     "tags": {"amenity": "library", "name": "Main Library", "website": "mainlib.org", "addr:city": "New Haven"}},
    {"type": "way", "id": 2, "center": {"lat": 41.35, "lon": -72.95},
     "tags": {"amenity": "nursing_home", "name": "Sunrise Senior Living", "email": "info@sunrise.example"}},
    {"type": "node", "id": 3, "lat": 41.30, "lon": -72.90, "tags": {"amenity": "library"}},  # no name -> skipped
    {"type": "node", "id": 4, "lat": 41.40, "lon": -72.80,
     "tags": {"social_facility": "assisted_living", "name": "Elm Assisted Living"}},
]


def test_parse_and_classify():
    places = sourcing.parse_elements(OVERPASS_ELEMENTS, 41.3083, -72.9279, ["library", "senior_living"])
    names = [p["name"] for p in places]
    assert names == ["Main Library", "Sunrise Senior Living", "Elm Assisted Living"]  # sorted by distance
    assert places[0]["website"] == "https://mainlib.org"
    assert places[1]["category"] == "senior_living" and places[1]["email"] == "info@sunrise.example"


def test_overpass_query_contains_radius_and_filters():
    q = sourcing.build_overpass_query(41.3, -72.9, 10, ["school"])
    assert 'nwr["amenity"="school"]["name"](around:16093,41.300000,-72.900000);' in q


def test_search_and_import_flow(admin, app, monkeypatch):
    monkeypatch.setattr(sourcing, "geocode", lambda q: (41.3083, -72.9279, "New Haven, Connecticut"))
    monkeypatch.setattr(sourcing, "overpass", lambda q: OVERPASS_ELEMENTS)
    monkeypatch.setattr(enrich, "find_emails", lambda website, fetcher=None: ["events@mainlib.org"])
    resp = admin.post("/find/", data={"location": "New Haven, CT", "radius": "10", "categories": ["library", "senior_living"]})
    search_id = int(resp.location.rstrip("/").split("/")[-1])
    page = admin.get(f"/find/{search_id}").data.decode()
    assert "Main Library" in page and "Elm Assisted Living" in page
    with app.app_context():
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ?", (search_id,))]
    admin.post(f"/find/{search_id}/import", data={"ids": [str(i) for i in ids], "owner_id": "me", "find_emails": "1"})
    with app.app_context():
        leads = {r["name"]: r for r in query("SELECT * FROM leads")}
        assert set(leads) == {"Main Library", "Sunrise Senior Living", "Elm Assisted Living"}
        assert leads["Main Library"]["email"] == "events@mainlib.org"  # found on website
        assert leads["Sunrise Senior Living"]["email"] == "info@sunrise.example"  # from the map
        assert leads["Elm Assisted Living"]["email_status"] == "not_found"  # no website
        # Importing again adds nothing new (deduplicated by map id).
    admin.post(f"/find/{search_id}/import", data={"all_new": "1"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM leads") == 3


# --- Email finder -------------------------------------------------------------------

class FakeFetcher:
    pages = {
        "https://www.oakschool.org": ('<a href="/contact-us">Contact</a><img src="logo@2x.png">'
                                      '<p>Webmaster: webmaster@oakschool.org</p>', "https://www.oakschool.org/"),
        "https://www.oakschool.org/contact-us": ('<a href="mailto:frontoffice@oakschool.org">Office</a> '
                                                 'Events: events [at] oakschool [dot] org '
                                                 'Vendor: someone@gmail.com', "https://www.oakschool.org/contact-us"),
    }

    def get(self, url):
        return self.pages.get(url.rstrip("/"))


def test_find_emails_ranks_site_domain_and_role_addresses(app):
    with app.app_context():
        emails = enrich.find_emails("www.oakschool.org", fetcher=FakeFetcher())
    assert emails[0] in ("events@oakschool.org", "frontoffice@oakschool.org")
    assert "webmaster@oakschool.org" not in emails  # ignored prefix
    assert emails[-1] == "someone@gmail.com"  # off-domain address ranked last
    assert not any(e.endswith(".png") for e in emails)


# --- Templates ------------------------------------------------------------------------

def test_merge_fields_with_fallbacks(admin, app):
    lead_id = make_lead(admin, contact_name="")
    with app.app_context():
        lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
        ctx = merge_context(lead)
        assert render("Hi {{first_name|there}}, {{ name }} in {{city}} — {{group_name}}", ctx) == \
            "Hi there, Riverside Library in Hamden — The Test Tones"


# --- Sequences ------------------------------------------------------------------------

def _raw_reply(to_message_id, from_addr="events@riverside.org", body="We'd love to have you! What dates work?"):
    msg = EmailMessage()
    msg["From"] = f"Maria <{from_addr}>"
    msg["To"] = "group@example.org"
    msg["Subject"] = "Re: A cappella performance"
    msg["Message-ID"] = "<reply-1@riverside.org>"
    msg["In-Reply-To"] = to_message_id
    msg["References"] = to_message_id
    msg["Date"] = "Wed, 09 Dec 2026 10:00:00 -0500"
    msg.set_content(body + "\n\nOn Tue, Dec 8, 2026 the group wrote:\n> original text")
    return msg.as_bytes()


def test_full_sequence_with_bump_threading_and_reply(admin, app):
    lead_id = make_lead(admin)
    with app.app_context():
        result = enroll_leads([lead_id], 1, user_id=1)  # "Schools & libraries — intro", 3 emails
        assert result["enrolled"] == [lead_id]

        # Step 1 goes out on the next run.
        assert process_due(now=TUESDAY_3PM)["sent"] == 1
        first = query("SELECT * FROM messages WHERE lead_id = ?", (lead_id,), one=True)
        assert first["status"] == "dry_run" and first["subject"] == "A cappella performance for Riverside Library?"
        assert "Hi Maria" in first["body"] and "/u/%d/" % lead_id in first["body"] and "1 Chapel St" in first["body"]
        assert scalar("SELECT status FROM leads WHERE id = ?", (lead_id,)) == "contacted"

        # Nothing more is due the same day.
        assert process_due(now=TUESDAY_3PM + timedelta(hours=1))["sent"] == 0

        # Five days later the bump goes out as a reply in the same thread.
        assert process_due(now=TUESDAY_3PM + timedelta(days=5, minutes=1), ignore_window=True)["sent"] == 1
        bump = query("SELECT * FROM messages WHERE lead_id = ? ORDER BY id DESC", (lead_id,), one=True)
        assert bump["subject"] == "Re: A cappella performance for Riverside Library?"
        assert bump["in_reply_to"] == first["message_id"]

        # They reply -> sequence stops, lead marked replied.
        assert handle_raw_message(_raw_reply(bump["message_id"])) == "matched"
        assert handle_raw_message(_raw_reply(bump["message_id"])) == "duplicate"
        assert scalar("SELECT status FROM leads WHERE id = ?", (lead_id,)) == "replied"
        assert scalar("SELECT status FROM enrollments WHERE lead_id = ?", (lead_id,)) == "stopped"
        reply = query("SELECT * FROM messages WHERE direction = 'in'", one=True)
        assert "original text" not in reply["body"]  # quoted history trimmed

        # Third email never goes out.
        assert process_due(now=TUESDAY_3PM + timedelta(days=30), ignore_window=True)["sent"] == 0
    page = admin.get(f"/leads/{lead_id}").data.decode()
    assert "What dates work?" in page and "Replied" in page


def test_send_window_and_daily_limit(admin, app):
    ids = [make_lead(admin, name=f"Venue {i}", email=f"v{i}@example.net") for i in range(5)]
    with app.app_context():
        from crm.settings_store import set_settings
        set_settings({"daily_send_limit": "3"})
        enroll_leads(ids, 3, user_id=1)
        saturday = TUESDAY_3PM + timedelta(days=4)
        assert process_due(now=saturday)["status"] == "skipped"  # weekend
        night = TUESDAY_3PM + timedelta(hours=7)  # 10–11pm ET
        assert process_due(now=night)["status"] == "skipped"
        assert process_due(now=TUESDAY_3PM)["sent"] == 3  # daily cap
        assert process_due(now=TUESDAY_3PM + timedelta(minutes=5))["detail"] == "Daily send limit reached"


def test_bounce_marks_email_bad(admin, app):
    lead_id = make_lead(admin)
    with app.app_context():
        enroll_leads([lead_id], 1, user_id=1)
        process_due(now=TUESDAY_3PM)
        sent = query("SELECT message_id FROM messages", one=True)["message_id"]
        bounce = EmailMessage()
        bounce["From"] = "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"
        bounce["Subject"] = "Delivery Status Notification (Failure)"
        bounce["Message-ID"] = "<bounce-1@google.com>"
        bounce.set_content(f"Address not found.\n\nMessage-ID: {sent}\n")
        assert handle_raw_message(bounce.as_bytes()) == "bounce"
        assert scalar("SELECT email_status FROM leads WHERE id = ?", (lead_id,)) == "bounced"
        assert scalar("SELECT stop_reason FROM enrollments") == "bounced"


def test_reply_asking_to_stop_opts_out(admin, app):
    lead_id = make_lead(admin)
    with app.app_context():
        enroll_leads([lead_id], 1, user_id=1)
        process_due(now=TUESDAY_3PM)
        sent = query("SELECT message_id FROM messages", one=True)["message_id"]
        handle_raw_message(_raw_reply(sent, body="Please remove me from your list."))
        lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
        assert lead["opted_out"] == 1 and lead["status"] == "do_not_contact"


def test_unsubscribe_link(admin, app):
    lead_id = make_lead(admin)
    with app.app_context():
        token = unsubscribe_token(lead_id)
    anon = app.test_client()
    assert anon.get(f"/u/{lead_id}/wrongtoken").status_code == 404
    assert b"Unsubscribe" in anon.get(f"/u/{lead_id}/{token}").data
    anon.post(f"/u/{lead_id}/{token}")
    with app.app_context():
        assert scalar("SELECT opted_out FROM leads WHERE id = ?", (lead_id,)) == 1
        assert enroll_leads([lead_id], 1)["skipped"] == [("Riverside Library", "opted out")]


def test_manual_status_change_stops_sequence(admin, app):
    lead_id = make_lead(admin)
    with app.app_context():
        enroll_leads([lead_id], 1, user_id=1)
    admin.post(f"/leads/{lead_id}/status", data={"status": "negotiating"})
    with app.app_context():
        assert scalar("SELECT stop_reason FROM enrollments") == "status_changed"


def test_manual_email_and_note_in_timeline(admin, app):
    lead_id = make_lead(admin)
    admin.post(f"/leads/{lead_id}/note", data={"note": "Called, left voicemail"})
    admin.post(f"/leads/{lead_id}/email", data={"subject": "Hello {{name}}", "body": "Hi {{first_name}}!"})
    page = admin.get(f"/leads/{lead_id}").data.decode()
    assert "Called, left voicemail" in page and "Hello Riverside Library" in page and "Hi Maria!" in page


def test_bulk_actions_and_csv(admin, app):
    a, b = make_lead(admin, name="A Venue", email="a@x.org"), make_lead(admin, name="B Venue", email="")
    admin.post("/leads/bulk", data={"ids": [str(a), str(b)], "action": "enroll", "campaign_id": "1"})
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM enrollments") == 1  # B has no email
    csv_text = admin.get("/leads/export.csv").data.decode()
    assert "A Venue" in csv_text and "B Venue" in csv_text
    from io import BytesIO
    upload = BytesIO(b"Name,Email,Category,City\nNew Spot,new@spot.org,Restaurant,Boston\nDup,a@x.org,,\n")
    admin.post("/leads/import", data={"file": (upload, "contacts.csv")}, content_type="multipart/form-data")
    with app.app_context():
        assert scalar("SELECT category FROM leads WHERE name = 'New Spot'") == "restaurant"
        assert scalar("SELECT COUNT(*) FROM leads WHERE name = 'Dup'") == 0


def test_campaign_editor_validates_merge_fields(admin):
    resp = admin.post("/campaigns/new", data={
        "name": "Test", "step_subject": ["Hi {{nmae}}"], "step_body": ["Body"], "step_delay": ["0"]},
        follow_redirects=True)
    assert b"unknown merge field" in resp.data
    resp = admin.post("/campaigns/new", data={
        "name": "Test", "step_subject": ["Hi {{name}}", ""], "step_body": ["Body", "Bump"], "step_delay": ["0", "3"]})
    assert resp.status_code == 302


def test_every_page_renders(admin):
    lead_id = make_lead(admin)
    for url in ["/", "/leads/", f"/leads/{lead_id}", f"/leads/{lead_id}/edit", "/leads/new", "/leads/import",
                "/find/", "/campaigns/", "/campaigns/1", "/campaigns/1/edit", "/campaigns/new", "/activity",
                "/settings/", "/settings/members", "/settings/email", "/account"]:
        assert admin.get(url).status_code == 200, url
