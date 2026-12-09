"""Starter campaigns created on first setup. Edit them freely in the app."""
from .db import get_db, now_iso

STARTER_CAMPAIGNS = [
    {
        "name": "Schools & libraries — intro",
        "category": "school",
        "description": "Free/low-cost assembly or library program pitch. Three touches over ~2 weeks.",
        "steps": [
            (
                0,
                "A cappella performance for {{name}}?",
                """Hi {{first_name|there}},

I'm {{sender_name}}, and I help book performances for {{group_name}}. We're a student a cappella group, and we'd love to perform for the community at {{name}}.

We usually do a 20–45 minute set that works well for assemblies, music classes, library programs, or after-school events, and we're happy to add a short Q&A about singing and arranging. We'll be travelling through {{city|your area}} and are flexible on dates.

Would this be of interest? If so, who would be the best person to talk with about scheduling?

Thanks so much,
{{signature}}""",
            ),
            (
                5,
                "",
                """Hi {{first_name|there}},

Just bumping this up in case it got buried. We'd still love to sing for {{name}}. Happy to send a recording or a sample set list if that would help.

Best,
{{signature}}""",
            ),
            (
                7,
                "",
                """Hi {{first_name|there}},

One last note from me. If a performance isn't a fit this year, no problem at all. If it might be in the future, just reply and we'll keep you on our list.

All the best,
{{signature}}""",
            ),
        ],
    },
    {
        "name": "Senior living — intro",
        "category": "senior_living",
        "description": "Resident-activity performance pitch for retirement and assisted-living communities.",
        "steps": [
            (
                0,
                "Live a cappella music for your residents",
                """Hi {{first_name|there}},

I'm {{sender_name}} from {{group_name}}, a student a cappella group. We love performing for retirement communities, and residents tend to enjoy our mix of classic standards and newer songs.

We can do a 30–45 minute set in a common room or dining area (no sound system needed) and are flexible on timing. Would {{name}} be interested in having us for an activities slot?

Warmly,
{{signature}}""",
            ),
            (
                5,
                "",
                """Hi {{first_name|there}},

Following up on my note about a performance for your residents. Is there an activities director I should reach out to instead?

Thank you,
{{signature}}""",
            ),
            (
                7,
                "",
                """Hi {{first_name|there}},

Last follow-up from me. We'd be glad to sing at {{name}} whenever the timing works. Just reply to this email anytime.

Best wishes,
{{signature}}""",
            ),
        ],
    },
    {
        "name": "Restaurants & venues — intro",
        "category": "restaurant",
        "description": "Pitch for live music nights, private events, and venue bookings.",
        "steps": [
            (
                0,
                "Live a cappella at {{name}}",
                """Hi {{first_name|there}},

I'm {{sender_name}} with {{group_name}}. We're an a cappella group booking performances in {{city|your area}}, and we think a short live set could be a great fit for {{name}}, whether that's a weekend evening, a special event, or a private party you're hosting.

We're fully self-contained (no instruments or setup needed). Would you be open to a quick conversation about it?

Thanks,
{{signature}}""",
            ),
            (
                4,
                "",
                """Hi {{first_name|there}},

Quick follow-up on the note below. Happy to share a video so you can hear us first.

Best,
{{signature}}""",
            ),
            (
                7,
                "",
                """Hi {{first_name|there}},

Closing the loop here. If live music ever makes sense for {{name}}, just reply and we'll find a date.

Cheers,
{{signature}}""",
            ),
        ],
    },
]


def seed_default_campaigns(user_id):
    conn = get_db()
    if conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0]:
        return
    now = now_iso()
    for campaign in STARTER_CAMPAIGNS:
        cur = conn.execute(
            "INSERT INTO campaigns (name, description, category, active, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, 1, ?, ?, ?)",
            (campaign["name"], campaign["description"], campaign["category"], user_id, now, now),
        )
        for position, (delay, subject, body) in enumerate(campaign["steps"], start=1):
            conn.execute(
                "INSERT INTO campaign_steps (campaign_id, position, delay_days, subject, body) VALUES (?, ?, ?, ?, ?)",
                (cur.lastrowid, position, delay, subject, body),
            )
    conn.commit()
