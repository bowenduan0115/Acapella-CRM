"""Shared labels for lead statuses and categories.

To add a new pipeline stage or lead category, add it here. Categories that
can be searched on the map also need an entry in `crm/sourcing.py`
(`SEARCH_FILTERS`).
"""

# Pipeline stages, in order. key -> (label, colour class used by the CSS)
LEAD_STATUSES = {
    "new": ("New", "slate"),
    "contacted": ("Contacted", "blue"),
    "replied": ("Replied", "violet"),
    "negotiating": ("In talks", "amber"),
    "booked": ("Booked", "green"),
    "not_interested": ("Not interested", "gray"),
    "do_not_contact": ("Do not contact", "red"),
}

# Statuses where automated follow-ups must stop (a human has taken over).
HUMAN_STATUSES = {"replied", "negotiating", "booked", "not_interested", "do_not_contact"}

LEAD_CATEGORIES = {
    "school": "Schools (K-12)",
    "college": "Colleges & universities",
    "library": "Libraries",
    "senior_living": "Retirement & senior living",
    "restaurant": "Restaurants",
    "cafe": "Cafés",
    "bar": "Bars & pubs",
    "community_center": "Community centers",
    "worship": "Places of worship",
    "arts_venue": "Theaters, arts centers & museums",
    "hospital": "Hospitals",
    "event_venue": "Hotels & event venues",
    "corporate": "Companies & corporate events",
    "private": "Private events",
    "other": "Other",
}

EMAIL_STATUSES = {
    "missing": "No email yet",
    "found": "Found on website",
    "confirmed": "Confirmed",
    "not_found": "Not found",
    "bounced": "Bounced",
}

ENROLLMENT_STOP_REASONS = {
    "replied": "they replied",
    "bounced": "email bounced",
    "opted_out": "they opted out",
    "manual": "stopped by a member",
    "status_changed": "lead moved past outreach",
    "no_email": "lead has no email",
    "campaign_deleted": "campaign deleted",
}


def status_label(key):
    return LEAD_STATUSES.get(key, (key, "slate"))[0]


def category_label(key):
    return LEAD_CATEGORIES.get(key, key or "Other")
