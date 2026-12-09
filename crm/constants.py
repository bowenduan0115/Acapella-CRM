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
    "cancelled": "cancelled before sending",
}


def status_label(key):
    return LEAD_STATUSES.get(key, (key, "slate"))[0]


def category_label(key):
    return LEAD_CATEGORIES.get(key, key or "Other")

# For matching leads by state: "Connecticut", "connecticut" and "CT" are the same place.
US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}


def state_code(value):
    """'Connecticut' / 'ct' / 'CT' -> 'CT'; anything else is returned uppercased as-is."""
    value = (value or "").strip()
    if value.upper() in US_STATES:
        return value.upper()
    for code, name in US_STATES.items():
        if name.lower() == value.lower():
            return code
    return value.upper()
