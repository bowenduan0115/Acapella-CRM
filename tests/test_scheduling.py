"""Emails are scheduled for workday mornings in the venue's time zone, confirmed first, and cancellable."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from conftest import make_lead

from crm import outreach
from crm.db import query, scalar
from crm.outreach import enroll_leads, process_due

UTC = timezone.utc


def _lead(**kw):
    base = {"state": None, "lon": None}
    base.update(kw)
    return base


def test_first_email_goes_out_the_next_workday_morning_in_the_venues_time_zone(app):
    settings = {"send_window_start": "9", "timezone": "America/New_York"}
    ca = _lead(state="CA")
    # Friday 4pm Pacific -> Monday 9am Pacific.
    friday = datetime(2027, 3, 5, 16, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
    at = outreach.first_send_time(ca, settings, friday)
    assert at.astimezone(ZoneInfo("America/Los_Angeles")) == datetime(2027, 3, 8, 9, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
    # Early on a workday morning -> that same morning.
    early = datetime(2027, 3, 9, 7, 30, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert outreach.first_send_time(ca, settings, early).astimezone(ZoneInfo("America/Los_Angeles")).day == 9
    # Holidays are skipped (Thanksgiving and the Friday after).
    wed = datetime(2027, 11, 24, 12, 0, tzinfo=ZoneInfo("America/New_York"))
    assert outreach.first_send_time(_lead(state="CT"), settings, wed).astimezone(ZoneInfo("America/New_York")).date() == date(2027, 11, 29)
    # No state: longitude decides.
    assert outreach.venue_timezone(_lead(lon=-121.9), settings).key == "America/Los_Angeles"
    assert outreach.venue_timezone(_lead(lon=-72.9), settings).key == "America/New_York"


def test_us_holidays():
    h = outreach.us_holidays(2027)
    assert {date(2027, 1, 18), date(2027, 5, 31), date(2027, 7, 5), date(2027, 11, 25), date(2027, 12, 24)} <= h


def test_confirm_then_schedule_then_cancel(admin, app):
    a = make_lead(admin, name="A Venue", email="a@x.org", state="CA")
    b = make_lead(admin, name="B Venue", email="b@y.org", state="CA")
    page = admin.post("/scheduled/confirm", data={"ids": [str(a), str(b)], "campaign_id": "1"}).data.decode()
    assert "Schedule 2 emails?" in page and ("PST" in page or "PDT" in page)
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM enrollments") == 0   # nothing until confirmed
    admin.post("/scheduled/create", data={"ids": [str(a), str(b)], "campaign_id": "1"})
    with app.app_context():
        rows = query("SELECT * FROM enrollments ORDER BY lead_id")
        assert len(rows) == 2 and rows[0]["batch_id"] == rows[1]["batch_id"]
        local = datetime.fromisoformat(rows[0]["next_send_at"]).astimezone(ZoneInfo("America/Los_Angeles"))
        assert local.hour == 9 and local.weekday() < 5
        batch = rows[0]["batch_id"]
    page = admin.get("/scheduled/").data.decode()
    assert "A Venue" in page and "B Venue" in page and "Cancel this batch" in page

    # Cancel one venue, then the rest of the batch.
    admin.post(f"/scheduled/{rows[0]['id']}/cancel")
    with app.app_context():
        assert scalar("SELECT status FROM enrollments WHERE id = ?", (rows[0]["id"],)) == "stopped"
        assert scalar("SELECT stop_reason FROM enrollments WHERE id = ?", (rows[0]["id"],)) == "cancelled"
    admin.post(f"/scheduled/batch/{batch}/cancel")
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM enrollments WHERE status = 'active'") == 0
        # Nothing goes out, even long after.
        assert process_due(now=datetime.now(UTC) + timedelta(days=10), ignore_window=True)["sent"] == 0


def test_pause_stops_everything(admin, app):
    a = make_lead(admin, name="A Venue", email="a@x.org")
    admin.post("/scheduled/create", data={"ids": [str(a)], "campaign_id": "1"})
    admin.post("/scheduled/pause", data={"paused": "1"})
    assert "All email sending is paused" in admin.get("/leads/").data.decode()
    later = datetime.now(UTC) + timedelta(days=10)
    with app.app_context():
        assert process_due(now=later, ignore_window=True)["detail"] == "Sending is paused"
    admin.post("/scheduled/pause", data={"paused": "0"})
    with app.app_context():
        assert process_due(now=later, ignore_window=True)["sent"] == 1


def test_one_venue_from_its_page_is_scheduled_without_a_batch_prompt(admin, app):
    a = make_lead(admin, name="A Venue", email="a@x.org")
    page = admin.post(f"/leads/{a}/enroll", data={"campaign_id": "1"}, follow_redirects=True).data.decode()
    assert "Scheduled: the first email goes out" in page
