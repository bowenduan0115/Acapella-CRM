"""The call list."""
from conftest import make_lead

from crm.db import execute, query, scalar


def test_call_list_shows_leads_without_email(admin, app):
    a = make_lead(admin, name="Seacrest Village", category="senior_living", email="", phone="203-555-0101")
    b = make_lead(admin, name="Talmadge Park", category="senior_living", email="", phone="")
    make_lead(admin, name="Has Email Library", email="events@lib.org", phone="203-555-0199")
    with app.app_context():
        execute("UPDATE leads SET contact_form_url = 'https://talmadge.example/contact' WHERE id = ?", (b,))
    page = admin.get("/calls/").data.decode()
    assert "Seacrest Village" in page and "tel:203-555-0101" in page
    assert "the activities or life enrichment director" in page
    assert "Has Email Library" not in page
    assert "No phone or email (1)" in page and "Look up their number" in page
    assert "https://talmadge.example/contact" in page


def test_logging_calls(admin, app):
    lead_id = make_lead(admin, name="Seacrest Village", category="senior_living", email="", phone="203-555-0101",
                        contact_name="")
    admin.post(f"/calls/{lead_id}", data={"outcome": "left_message", "note": "spoke to front desk"})
    with app.app_context():
        lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
        assert lead["next_follow_up"] is not None
        assert "Left a message: spoke to front desk" in scalar("SELECT summary FROM activities WHERE kind = 'call'")
    assert "Left a message" in admin.get("/calls/").data.decode()  # last call shows on the list
    # Getting the email takes the lead off the call list, ready for a campaign.
    admin.post(f"/calls/{lead_id}", data={"outcome": "got_email", "email": "LPark@Seacrest.org",
                                         "contact_name": "Linda Park", "contact_role": "Activities Director"})
    with app.app_context():
        lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    assert (lead["email"], lead["email_status"], lead["contact_name"]) == ("lpark@seacrest.org", "confirmed", "Linda Park")
    assert "<strong>Seacrest Village</strong>" not in admin.get("/calls/").data.decode()


def test_call_outcomes_not_interested_and_wrong_number(admin, app):
    a = make_lead(admin, name="Pine Manor", email="", phone="203-555-0102")
    b = make_lead(admin, name="Oak Hall", email="", phone="203-555-0103")
    admin.post(f"/calls/{a}", data={"outcome": "not_interested"})
    admin.post(f"/calls/{b}", data={"outcome": "wrong_number"})
    admin.post(f"/calls/{b}", data={"outcome": "got_email", "email": "not-an-email"})  # rejected
    with app.app_context():
        assert scalar("SELECT status FROM leads WHERE id = ?", (a,)) == "not_interested"
        assert scalar("SELECT phone FROM leads WHERE id = ?", (b,)) is None
        assert scalar("SELECT email FROM leads WHERE id = ?", (b,)) in (None, "")
    page = admin.get("/calls/").data.decode()
    assert "<strong>Pine Manor</strong>" not in page and "No phone or email (1)" in page


def test_booking_a_gig_on_the_phone(admin, app):
    from conftest import make_lead
    lead_id = make_lead(admin, name="Maple Grove Senior Living", category="senior_living", email="", phone="203-555-0142")
    admin.post(f"/calls/{lead_id}", data={"outcome": "booked", "gig_date": "2027-05-01", "start_time": "14:00",
                                          "note": "Spoke to Linda in activities"})
    with app.app_context():
        assert scalar("SELECT status FROM leads WHERE id = ?", (lead_id,)) == "booked"
        gig = query("SELECT * FROM gigs WHERE lead_id = ?", (lead_id,), one=True)
        assert (gig["gig_date"], gig["start_time"]) == ("2027-05-01", "14:00")
    admin.post(f"/calls/{lead_id}", data={"outcome": "interested"})  # booked venues aren't moved back
    with app.app_context():
        assert scalar("SELECT status FROM leads WHERE id = ?", (lead_id,)) == "booked"


def test_log_a_call_from_the_venue_page(admin, app):
    lead_id = make_lead(admin, name="Oak High", category="school", email="office@oak.org", phone="203-555-0150")
    page = admin.get(f"/leads/{lead_id}").data.decode()
    assert "Log a call" in page and 'href="tel:203-555-0150"' in page
    resp = admin.post(f"/calls/{lead_id}", data={"outcome": "interested", "note": "Choir director wants spring dates",
                                                 "back": f"/leads/{lead_id}#timeline"})
    assert resp.location.endswith(f"/leads/{lead_id}#timeline")
    with app.app_context():
        assert scalar("SELECT status FROM leads WHERE id = ?", (lead_id,)) == "negotiating"
