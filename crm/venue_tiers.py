"""Which venues are likely to have a budget for performers ("high-end"), and which almost never do.

Each rule adds or takes away points, with a reason shown on the venue (hover the 💎 badge).
Two kinds of evidence:
- from the map: the venue's name, its map tags and its website address (known right after a search);
- from its website: words on its own pages ("tuition", "entrance fee", "Title I"), added once the
  email finder has read the site.

A venue with 2+ points is high-end (💎), -2 or less is "tight budget". Edit freely: rules are
(regular expression, points, reason). Matching ignores case.
"""
import re

HIGH, LOW = 2, -2

# --- From the map ---------------------------------------------------------------------------

NAME_RULES = {
    "school": [
        (r"(?<!college )\b(preparatory|prep school|country day|day school)\b", 2, "Private-school name (prep / day school)"),
        (r"\bmagnet\b", -2, "Magnet school (public)"),
        (r"\bcollege prep", -1, "College-prep charter name"),
        (r"\b(episcopal|friends school|quaker|waldorf|jesuit|lyc[ée]e|international school|independent school)\b", 2,
         "Independent/private school"),
        (r"\bmontessori\b", 1, "Montessori (usually private)"),
        (r"\b(kipp|rocketship|aspire|achievement first|success academy|summit public|uncommon|alpha public|"
         r"downtown college prep|ace charter|navigator|voices college)\b", -2, "Charter network (public, tight budgets)"),
        (r"\bcharter\b", -1, "Charter school (public)"),
    ],
    "senior_living": [
        (r"\b(belmont village|sunrise|atria|classic residence|vi at|the forum at|kendal|erickson|maplewood|"
         r"watermark|sagebrook|aegis|benchmark|brightview|the sequoias|channing house|webster house|moldaw|"
         r"peninsula regent|stoneridge creek|canterbury woods|smith ranch|spring lake village|"
         r"saratoga retirement|casa de las campanas|la jolla village|goodwin house|ingleside|collington|"
         r"acts retirement|the kensington|merrill gardens|whitney center|evergreen woods|duncaster|"
         r"seabury|mclean|essex meadows|the hearth|the residence at)\b", 3, "Upscale senior living brand"),
        (r"\b(life plan|continuing care|ccrc|retirement community|retirement residence)\b", 2,
         "Retirement community (often entrance-fee)"),
        (r"\b(nursing|rehab|rehabilitation|convalescent|post[- ]?acute|sub-?acute|skilled|transitional care|"
         r"health ?care center|care center|healthcare)\b", -2, "Nursing or rehab facility (tight activity budget)"),
        (r"\b(apartments|senior housing|affordable|section 8|hud|housing)\b", -2, "Affordable/subsidized senior housing"),
        (r"\b(board and care|care home|residential care|adult day|adult family home)\b", -1, "Small care home or day program"),
    ],
    "restaurant": [
        (r"\b(steakhouse|chophouse|brasserie|bistro|wine bar|supper club|grill room)\b", 1, "Upscale restaurant style"),
    ],
}

TAG_RULES = [
    # (tag, regular expression on its value, points, reason, categories or None for all)
    ("operator:type", r"^(private)$", 2, "Private (map)", {"school"}),
    ("operator:type", r"^(religious)$", 1, "Religious private school (map)", {"school"}),
    ("operator:type", r"^(public|government|community)$", -2, "Public school (map)", {"school"}),
    ("fee", r"^yes$", 1, "Charges fees (map)", {"school"}),
    ("social_facility", r"^nursing_home$", -1, "Nursing home (map)", {"senior_living"}),
    ("cuisine", r"(fine_dining|french|steak_house)", 1, "Upscale cuisine (map)", {"restaurant"}),
]

# A school whose website is on its district's site is a public school.
DISTRICT_SITE_RE = re.compile(r"(k12|usd\.|isd\.|unified|district|boe\.|publicschools|public-schools|"
                              r"ps\.(org|net|us|k12)$|sd\d*\.(org|net|us)$|schools\.(org|net|us|com)$|\.[a-z]{2}\.us$)",
                              re.I)  # nhps.net, sjusd.org, hartfordschools.org, ci.milford.ct.us

# --- From the venue's own website -----------------------------------------------------------

SITE_RULES = {
    "school": [
        (r"\btuition\b(?![- ]free)(?<!no tuition)(?<!free tuition)", 2, "Charges tuition (private school)"),
        (r"\b(tuition[- ]free|no tuition|free tuition)\b", -2, "Tuition-free (public)"),
        (r"\bindependent school\b", 2, "Independent school"),
        (r"\b(annual fund|capital campaign|endowment|gala|auction|parents'? association)\b", 1,
         "Active fundraising (annual fund, gala…)"),
        (r"\b(performing arts center|theater|theatre|auditorium|concert hall|black box)\b", 1, "Has a performance space"),
        (r"\btitle i\b", -2, "Title I school (low-income funding)"),
        (r"\bfree (and|&) reduced\b", -1, "Free/reduced-price meals program"),
    ],
    "senior_living": [
        (r"\b(entrance fee|entry fee|refundable contract|continuing care|life plan community|life care contract)\b", 2,
         "Entrance-fee / life plan community"),
        (r"\b(luxury|upscale|resort-style|concierge|valet|fine dining|chef-prepared|sommelier|wine bar|private dining)\b",
         1, "Upscale amenities"),
        (r"\b(performing arts|auditorium|theater|theatre|concert series|lecture series|grand piano|ballroom)\b", 1,
         "Hosts performances or has a stage"),
        (r"\b(medicaid|medi-cal)\b", -1, "Accepts Medicaid"),
    ],
    "library": [
        (r"\bfriends of the [\w ]*library\b", 1, "Has a Friends group (funds programs)"),
        (r"\b(concert series|music series|live music)\b", 1, "Runs a concert series"),
    ],
    "restaurant": [
        (r"\b(tasting menu|sommelier|private dining room|chef's table|wine list)\b", 1, "Fine dining"),
    ],
    "cafe": [
        (r"\b(live music|open mic|concert)\b", 1, "Hosts live music"),
    ],
}


def _rule(pattern, text):
    return re.search(pattern, text or "", re.I) is not None


def map_signals(name, category, tags=None, website=None):
    """Points from the map: [{"label", "points", "source": "map"}]."""
    reasons = []
    for pattern, points, label in NAME_RULES.get(category, []):
        if _rule(pattern, name):
            reasons.append({"label": label, "points": points, "source": "map"})
    for tag, pattern, points, label, cats in TAG_RULES:
        if (cats is None or category in cats) and _rule(pattern, (tags or {}).get(tag)):
            if not any(r["label"] == label for r in reasons):
                reasons.append({"label": label, "points": points, "source": "map"})
    if category == "school" and website:
        host = re.sub(r"^https?://", "", website.lower()).split("/")[0]
        if DISTRICT_SITE_RE.search(host) or host.endswith(".gov"):
            reasons.append({"label": "On a district or town website (public school)", "points": -2, "source": "map"})
    return reasons


def site_signals(text, category):
    """Points from the words on the venue's own pages: [{"label", "points", "source": "site"}]."""
    reasons = []
    for pattern, points, label in SITE_RULES.get(category, []):
        if _rule(pattern, text):
            reasons.append({"label": label, "points": points, "source": "site"})
    return reasons


def combine(reasons):
    """(tier, reasons): "high", "low" or None."""
    score = sum(r["points"] for r in reasons)
    tier = "high" if score >= HIGH else "low" if score <= LOW else None
    return tier, reasons


def with_site(reasons, site_reasons):
    """Replace the website part of a venue's reasons with a fresh reading of its site."""
    return [r for r in (reasons or []) if r.get("source") != "site"] + list(site_reasons or [])
