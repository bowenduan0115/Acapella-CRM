"""Who the email finder looks for on a venue's website, by venue type.

When the finder sees an email on a page, it reads the text around it (the
person's name and job title, e.g. "Maria Lopez · Choir Director") and checks
it against these lists:

- "best": the person who would most likely book a performance. An email next
  to one of these titles goes straight to the top.
- "good": related people or departments, preferred over a general inbox.

AVOID_ROLES apply to every venue type and push an email down the list.

Edit freely: add a title, remove one, or add a list for a venue type that
doesn't have one yet (keys are the venue types in constants.LEAD_CATEGORIES).
Write titles in lowercase. Matching is by whole words, so "music" matches
"Music Teacher" but not "musical". Re-run "Find emails on websites" on your
leads afterwards to apply changes.
"""

TARGET_ROLES = {
    "school": {
        "best": [
            "choir", "choirs", "chorus", "choral", "chorale", "vocal music", "voice teacher",
            "music teacher", "music director", "director of music", "music department", "music educator",
            "a cappella",
        ],
        "good": [
            "music", "fine arts", "performing arts", "arts department", "band director", "band", "orchestra",
            "theater", "theatre", "drama", "student activities", "activities director",
        ],
    },
    "college": {
        "best": [
            "choir", "choirs", "chorus", "choral", "chorale", "choral activities", "glee club", "vocal music",
            "a cappella",
        ],
        "good": [
            "music department", "department of music", "school of music", "music", "performing arts",
            "student activities", "student life", "student engagement", "events",
        ],
    },
    "senior_living": {
        "best": [
            "life enrichment", "lifestyle director", "lifestyle coordinator", "lifestyle manager", "lifestyles",
            "resident engagement", "engagement director", "engagement manager", "engagement coordinator",
            "director of engagement", "activities director", "activity director", "director of activities",
            "activities coordinator", "activity coordinator", "activities manager", "recreation director",
            "recreation coordinator", "therapeutic recreation", "recreation therapist", "resident programs",
            "resident life", "resident services",
        ],
        "good": ["engagement", "activities", "activity", "recreation", "lifestyle", "programs", "programming", "events"],
    },
    "library": {
        "best": [
            "programming", "program coordinator", "programs coordinator", "programming librarian",
            "adult services", "adult programming", "events coordinator", "community engagement", "outreach",
        ],
        "good": ["programs", "events", "teen services", "youth services", "children's services", "branch manager"],
    },
    "community_center": {
        "best": ["program director", "program coordinator", "recreation director", "events coordinator"],
        "good": ["programs", "programming", "recreation", "events", "activities"],
    },
    "worship": {
        "best": [
            "music director", "director of music", "choir director", "minister of music", "music minister",
            "music ministry", "worship leader", "worship director", "organist",
        ],
        "good": ["music", "choir", "worship", "arts", "events"],
    },
    "arts_venue": {
        "best": ["programming", "booking", "talent buyer", "artistic director", "programs director"],
        "good": ["programs", "events", "education", "community engagement"],
    },
    "restaurant": {
        "best": ["events", "private events", "event coordinator", "entertainment", "booking"],
        "good": ["general manager", "manager", "music"],
    },
    "cafe": {
        "best": ["events", "booking", "entertainment"],
        "good": ["manager", "music"],
    },
    "bar": {
        "best": ["booking", "entertainment", "talent", "events", "live music"],
        "good": ["general manager", "manager", "music"],
    },
    "event_venue": {
        "best": ["events", "event coordinator", "event manager", "catering", "entertainment"],
        "good": ["sales", "manager"],
    },
    "hospital": {
        "best": ["arts in medicine", "arts in health", "volunteer services", "patient experience", "child life"],
        "good": ["community relations", "volunteer", "chaplain", "events"],
    },
    "corporate": {
        "best": ["events", "event coordinator", "employee engagement", "community relations"],
        "good": ["culture", "office manager"],
    },
}

# Used when a venue type has no list above (and added to every type's "good" list).
DEFAULT_ROLES = {
    "best": [],
    "good": ["events", "event coordinator", "booking", "programs", "activities", "entertainment", "community relations"],
}

# Roles that are almost never the right person to book a performance.
AVOID_ROLES = [
    "admissions", "enrollment", "billing", "accounts payable", "accounting", "payroll", "finance",
    "human resources", "careers", "employment", "jobs", "recruiting", "nurse", "nursing", "medical records",
    "athletics", "athletic", "coach", "transportation", "food services", "cafeteria", "maintenance", "facilities",
    "technology", "help desk", "it support", "registrar", "financial aid", "counselor", "counseling",
    "attendance", "privacy", "compliance", "media inquiries", "press",
    # Legal notices that districts print on every school's pages: never the school's own contact.
    "title ix", "section 504", "504 coordinator", "superintendent", "civil rights", "nondiscrimination",
    "non-discrimination", "affirmative action", "equity officer", "complaints", "ombudsman", "webmaster",
    "web master", "accessibility",
]

# Words in link text or addresses that point at pages worth reading (staff
# directories and the like). Role titles above are added to these automatically.
DIRECTORY_HINTS = ["staff", "faculty", "directory", "our team", "team", "leadership", "departments", "people", "who we are"]
GENERAL_HINTS = ["contact", "about", "events", "booking", "connect", "visit", "private events", "private parties",
                 "private dining", "parties", "host your event", "host an event", "functions", "banquets",
                 "catering", "entertainment", "live music", "get in touch", "reach us"]


def roles_for(category):
    """The "best" and "good" role lists for a venue type, with defaults added."""
    roles = TARGET_ROLES.get(category or "", {})
    best = list(roles.get("best", [])) + list(DEFAULT_ROLES["best"])
    good = [r for r in list(roles.get("good", [])) + DEFAULT_ROLES["good"] if r not in best]
    return {"best": list(dict.fromkeys(best)), "good": list(dict.fromkeys(good))}


# For the call list: who to ask for when you phone the front desk.
ASK_FOR = {
    "school": "the choir or music teacher (or fine arts chair)",
    "college": "the choral director or student activities office",
    "senior_living": "the activities or life enrichment director",
    "library": "whoever plans adult or community programs",
    "community_center": "the program director",
    "worship": "the music director",
    "arts_venue": "whoever books performances or community events",
    "restaurant": "the manager who books live music or events",
    "cafe": "the owner or manager",
    "bar": "whoever books live music",
    "hospital": "volunteer services or the patient experience office",
    "event_venue": "the events coordinator",
}


def ask_for(category):
    return ASK_FOR.get(category or "", "whoever books events or entertainment")
