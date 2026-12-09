"""Fill a fresh database with fake demo data so you can click around.

    DATABASE_PATH=instance/demo.sqlite3 python scripts/demo_data.py
    DATABASE_PATH=instance/demo.sqlite3 flask --app crm run

Log in as demo@example.org / demo-password. Never run this against your real database.
"""
import os
import sys
from datetime import timedelta
from email.message import EmailMessage

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SCHEDULER_ENABLED", "0")
os.environ["EMAIL_DRY_RUN"] = "1"

from crm import create_app  # noqa: E402
from crm import activity, sourcing  # noqa: E402
from crm.auth import create_user  # noqa: E402
from crm.db import execute, get_db, query, scalar, utcnow  # noqa: E402
from crm.inbox import handle_raw_message  # noqa: E402
from crm.outreach import enroll_leads, process_due, stop_enrollments  # noqa: E402
from crm.seed import seed_default_campaigns  # noqa: E402
from crm.settings_store import local_today, set_settings  # noqa: E402

PLACES = [
    ("library", "Hamden Public Library", 41.3962, -72.8968, "Hamden", "https://hamdenlibrary.example", "events@hamdenlibrary.example"),
    ("library", "Fair Haven Branch Library", 41.3109, -72.8960, "New Haven", "https://nhfpl.example", None),
    ("senior_living", "Whitney Center", 41.3412, -72.9101, "Hamden", "https://whitneycenter.example", "activities@whitneycenter.example"),
    ("senior_living", "Elm City Assisted Living", 41.3201, -72.9402, "New Haven", None, None),
    ("school", "Edgewood Magnet School", 41.3155, -72.9459, "New Haven", "https://edgewood.example", "office@edgewood.example"),
    ("school", "Hopkins School", 41.3240, -72.9640, "New Haven", "https://hopkins.example", "arts@hopkins.example"),
    ("school", "Westville Elementary", 41.3290, -72.9600, "New Haven", "https://westville.example", None),
    ("restaurant", "Atticus Bookstore Café", 41.3085, -72.9300, "New Haven", "https://atticus.example", "hello@atticus.example"),
    ("restaurant", "Mory's", 41.3114, -72.9310, "New Haven", "https://morys.example", "events@morys.example"),
    ("community_center", "Woodbridge Community Center", 41.3526, -73.0084, "Woodbridge", "https://woodbridge.example", "rec@woodbridge.example"),
]


def main():
    app = create_app()
    with app.app_context():
        if scalar("SELECT COUNT(*) FROM users"):
            print("Database already has data; use a fresh DATABASE_PATH for the demo.")
            return
        admin_id = create_user("demo@example.org", "Demo Admin", "demo-password", role="admin")
        member_id = create_user("sam@example.org", "Sam Tenor", "demo-password")
        set_settings({"group_name": "The Harmonic Notes", "mailing_address": "123 College St, New Haven, CT 06510",
                      "home_base": "New Haven, CT", "sender_name": "Demo Admin"})
        seed_default_campaigns(admin_id)

        # A fake search, stored exactly as a real one would be.
        search_id = sourcing.create_search("New Haven, CT", 10, ["school", "library", "senior_living", "restaurant", "community_center"], admin_id)
        elements = [
            {"type": "node", "id": i + 1, "lat": lat, "lon": lon,
             "tags": {"name": name, "website": site or "", "email": email or "", "addr:city": city,
                      **{"library": {"amenity": "library"}, "senior_living": {"amenity": "nursing_home"},
                         "school": {"amenity": "school"}, "restaurant": {"amenity": "restaurant"},
                         "community_center": {"amenity": "community_centre"}}[cat]}}
            for i, (cat, name, lat, lon, city, site, email) in enumerate(PLACES)
        ]
        places = sourcing.parse_elements(elements, 41.3083, -72.9279, ["school", "library", "senior_living", "restaurant", "community_center"])
        conn = get_db()
        for p in places:
            conn.execute(
                "INSERT INTO search_results (search_id, osm_key, name, category, city, state, lat, lon, distance_miles, website, email) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (search_id, p["osm_key"], p["name"], p["category"], p["city"], "CT", p["lat"], p["lon"], p["distance_miles"], p["website"], p["email"]))
        conn.execute("UPDATE searches SET status='done', result_count=?, lat=41.3083, lon=-72.9279, display_name='New Haven, Connecticut, United States', finished_at=created_at WHERE id=?", (len(places), search_id))
        conn.commit()
        ids = [r["id"] for r in query("SELECT id FROM search_results WHERE search_id = ? AND name NOT IN ('Woodbridge Community Center', 'Westville Elementary') ORDER BY distance_miles", (search_id,))]
        lead_ids = sourcing.import_results(search_id, ids, admin_id, owner_id=admin_id)
        execute("UPDATE leads SET state = 'CT'")
        execute("UPDATE leads SET owner_id = ? WHERE id IN (?, ?)", (member_id, lead_ids[1], lead_ids[3]))
        execute("UPDATE leads SET contact_name = 'Maria Lopez', contact_role = 'Programs Librarian' WHERE name = 'Hamden Public Library'")

        with_email = [r["id"] for r in query("SELECT id FROM leads WHERE email IS NOT NULL")]
        enroll_leads(with_email, 1, user_id=admin_id)
        now = utcnow()
        # Pretend the first emails went out a week ago and the bumps two days ago.
        process_due(now=now, ignore_window=True)
        execute("UPDATE messages SET created_at = ?", ((now - timedelta(days=7)).isoformat(),))
        execute("UPDATE enrollments SET next_send_at = ?", ((now - timedelta(minutes=1)).isoformat(),))
        process_due(now=now, ignore_window=True)

        lib = query("SELECT * FROM leads WHERE name = 'Hamden Public Library'", one=True)
        last = query("SELECT message_id FROM messages WHERE lead_id = ? ORDER BY id DESC", (lib["id"],), one=True)
        reply = EmailMessage()
        reply["From"] = f"Maria Lopez <{lib['email']}>"
        reply["To"] = "group@example.org"
        reply["Subject"] = "Re: A cappella performance for Hamden Public Library?"
        reply["Message-ID"] = "<demo-reply@hamdenlibrary.example>"
        reply["In-Reply-To"] = last["message_id"]
        reply.set_content("Hi! We'd love to have you for our Saturday family program. Are you free any weekend in March?\n\nMaria")
        handle_raw_message(reply.as_bytes())
        execute("UPDATE leads SET next_follow_up = ? WHERE id = ?", (local_today(), lib["id"]))
        activity.log(lib["id"], "note", "Spoke with Maria by phone. They can offer a $150 honorarium. Prefers 30 min set.", user_id=member_id)
        morys = query("SELECT id FROM leads WHERE name = \"Mory's\"", one=True)
        execute("UPDATE leads SET status = 'booked' WHERE id = ?", (morys["id"],))
        activity.log(morys["id"], "status_changed", "Status: Contacted → Booked", user_id=admin_id)
        stop_enrollments(morys["id"], "status_changed", user_id=admin_id)
        print("Demo data ready. Log in as demo@example.org / demo-password")


if __name__ == "__main__":
    main()
