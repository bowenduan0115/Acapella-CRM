"""Which venues are likely to have a budget for performers ("high-end"), and which almost never do.

Each rule adds or takes away points, with a reason shown on the venue (hover the 💎 badge).
Two kinds of evidence:
- from the map: the venue's name, its map tags and its website address (known right after a search);
- from its website: words on its own pages ("tuition", "entrance fee", "Title I"), added once the
  email finder has read the site.

A venue with 2+ points is high-end (💎), -2 or less is "tight budget". Edit freely: rules are
(regular expression, points, reason). Matching ignores case. After editing, `flask rescore-tiers`
re-scores venues already in the CRM.
"""
import re

HIGH, LOW = 2, -2

# --- From the map ---------------------------------------------------------------------------

# Venue types that often have a budget for performers: they start with these points and need one
# more sign to count as high-end: for a library, that it's a public library (or a Friends group,
# concerts); for a place of worship, its own website (an established congregation, and where its
# email comes from), a music program or a cathedral. NAME_RULES / TAG_RULES below take points away
# from the exceptions.
CATEGORY_BASE = {
    "library": (1, "Library (many budget for events and performers)"),
    "worship": (1, "Church or place of worship (many host concerts)"),
}

NAME_RULES = {
    "school": [
        (r"(?<!college )\b(preparatory|prep school|country day|day school)\b", 2, "Private-school name (prep / day school)"),
        (r"\bmagnet\b", -1, "Magnet school (public)"),
        (r"\b(performing arts|arts magnet|school of the arts|arts academy|music)\b", 2, "Arts or music school"),
        (r"(^|\s)(st\.?|saint)\s+(?!school\b)\w|\b(catholic|christian|lutheran|hebrew|jewish|yeshiva|islamic|"
         r"sacred heart|our lady|holy|blessed|parochial)\b", 1, "Religious-school name (usually private)"),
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
        (r"\b(assisted living|independent living|memory care|senior living|senior residences?|retirement (home|village))\b",
         1, "Assisted or independent living (mostly private pay)"),
        (r"\b(nursing|rehab|rehabilitation|convalescent|post[- ]?acute|sub-?acute|skilled|transitional care|"
         r"health ?care center|care center|healthcare)\b", -1, "Nursing or rehab facility (tighter activity budget)"),
        (r"\b(apartments|senior housing|affordable|section 8|hud|housing)\b", -2, "Affordable/subsidized senior housing"),
        (r"\b(board and care|care home|residential care|adult day|adult family home)\b", -1, "Small care home or day program"),
    ],
    "library": [
        (r"\b(public library|branch|county library|city library|community library|neighborhood library|"
         r"carnegie|free library|memorial library|town library|library district)\b", 1, "Public library"),
        (r"\b(little free library|book (exchange|swap|box|nook|kiosk)|bookmobile|public bookcase)\b", -3,
         "Book box or bookmobile, not a building"),
        (r"\b(school library|media cent(er|re)|elementary|middle school|high school|university|college|campus|"
         r"seminary)\b", -3, "Library inside a school or campus (not a public library)"),
        (r"\b(church|parish|episcopal|catholic|jesuit|society|province|temple|synagogue|monastery|abbey)\b", -3,
         "Church or society's own collection (not a public library)"),
        (r"\b(sciences?|philosophy|economy|economics|engineering|physics|chemistry|mathematics|business|research|"
         r"institute|center for|victims|archive)\b", -3, "Subject or research library (not a public library)"),
    ],
    "worship": [
        (r"\b(cathedral|basilica|minster)\b", 1, "Cathedral or basilica"),
        (r"\b(high school|school chapel|academy|university|college|campus|newman cent(er|re))\b", -3,
         "Chapel or ministry at a school or campus"),
        (r"\b(monastery|convent|carmel(ite)?|abbey|hermitage|retreat)\b", -1, "Monastery or retreat house"),
        (r"\b(hospital|medical cent(er|re)|hospice|nursing|rehab\w*|prison|jail|correctional|detention|airport)\b",
         -3, "Chapel inside a hospital, prison or airport"),
        (r"\b(wayside|roadside|grotto)\b", -3, "Shrine, not a congregation"),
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
    ("operator", r"(?i)(public library|county library|city library|city of|county of|town of|library district)", 1,
     "Run by a city or county (map)", {"library"}),
    ("fee", r"^yes$", 1, "Charges fees (map)", {"school"}),
    ("cuisine", r"(fine_dining|french|steak_house)", 1, "Upscale cuisine (map)", {"restaurant"}),
    ("building", r"^(cathedral|basilica)$", 1, "Cathedral or basilica (map)", {"worship"}),
    ("place_of_worship", r"^(shrine|wayside_shrine|lourdes_grotto|cross|wayside_cross)$", -3,
     "Shrine or cross, not a congregation (map)", {"worship"}),
    ("historic", r"^(wayside_shrine|wayside_cross)$", -3, "Shrine or cross, not a congregation (map)", {"worship"}),
]

# A library on a city/county website or a public library system's own (sjpl.org, nypl.org, sccld.org…).
PUBLIC_LIBRARY_SITE_RE = re.compile(r"(^|\.)(library|lib)\.|(library|lib|pl|pls|cl|cld|cls|lib\.[a-z]{2})\.(org|net|us|info)$|"
                                    r"\.gov$|\.[a-z]{2}\.us$|cityof|countyof|townof", re.I)
# Websites that aren't a congregation's own (a national church's directory, social media).
NOT_OWN_SITE_RE = re.compile(r"(churchofjesuschrist\.org|jw\.org|facebook\.com|instagram\.com|yelp\.com|google\.|"
                             r"linktr\.ee|salvationarmy|wikipedia\.org)", re.I)

# A school whose website is on its district's site is a public school.
DISTRICT_SITE_RE = re.compile(r"(k12|usd\.|isd\.|unified|district|boe\.|publicschools|public-schools|"
                              r"ps\.(org|net|us|k12)$|sd\d*\.(org|net|us)$|schools\.(org|net|us|com)$|\.[a-z]{2}\.us$)",
                              re.I)  # nhps.net, sjusd.org, hartfordschools.org, ci.milford.ct.us

# --- From the venue's own website -----------------------------------------------------------

SITE_RULES = {
    "school": [
        (r"\btuition\b(?![- ]free)(?<!no tuition)(?<!free tuition)", 2, "Charges tuition (private school)"),
        (r"\b(tuition[- ]free|no tuition|free tuition)\b", -1, "Tuition-free (public)"),
        (r"\bindependent school\b", 2, "Independent school"),
        (r"\b(annual fund|capital campaign|endowment|gala|auction|parents'? association)\b", 1,
         "Active fundraising (annual fund, gala…)"),
        (r"\b(performing arts center|theater|theatre|auditorium|concert hall|black box)\b", 1, "Has a performance space"),
        (r"\b(choirs?|chorus|chorale|glee club|a cappella|vocal ensemble|music department)\b", 1,
         "Has a choir or music program"),
        (r"\b(pto|pta|booster club|education foundation|parent teacher (organization|association))\b", 1,
         "Parent group or foundation that funds events"),
        (r"\btitle i\b", -2, "Title I school (low-income funding)"),
        (r"\bfree (and|&) reduced\b", -1, "Free/reduced-price meals program"),
    ],
    "senior_living": [
        (r"\b(entrance fee|entry fee|refundable contract|continuing care|life plan community|life care contract)\b", 2,
         "Entrance-fee / life plan community"),
        (r"\b(luxury|upscale|resort-style|concierge|valet|fine dining|chef-prepared|sommelier|wine bar|private dining)\b",
         1, "Upscale amenities"),
        (r"\b(performing arts|auditorium|theater|theatre|concert series|lecture series|grand piano|ballroom|"
         r"live music|musicians|entertainers)\b", 1, "Hosts performances or has a stage"),
        (r"\b(life enrichment|activities director|director of activities|activity calendar|calendar of events|"
         r"entertainment)\b", 1, "Plans activities and entertainment"),
        (r"\b(medicaid|medi-cal)\b", -1, "Accepts Medicaid"),
    ],
    "library": [
        (r"\bfriends of the [\w ]*library\b", 1, "Has a Friends group (funds programs)"),
        (r"\b(concert series|music series|live music|concerts?|performers?|performances)\b", 1,
         "Hosts concerts or performers"),
        (r"\blibrary foundation\b", 1, "Has a library foundation (funds programs)"),
    ],
    "worship": [
        (r"\b(concert series|music ministry|music director|director of music|organist|choirs?|recital)\b", 1,
         "Has a music program"),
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
    if category in CATEGORY_BASE:
        points, label = CATEGORY_BASE[category]
        reasons.append({"label": label, "points": points, "source": "map"})
    for pattern, points, label in NAME_RULES.get(category, []):
        if _rule(pattern, name):
            reasons.append({"label": label, "points": points, "source": "map"})
    for tag, pattern, points, label, cats in TAG_RULES:
        if (cats is None or category in cats) and _rule(pattern, (tags or {}).get(tag)):
            if not any(r["label"] == label for r in reasons):
                reasons.append({"label": label, "points": points, "source": "map"})
    host = re.sub(r"^https?://", "", (website or "").lower().strip()).split("/")[0].split(":")[0]
    if category == "library" and host:
        if host.endswith(".edu"):
            reasons.append({"label": "Campus library (not a public library)", "points": -3, "source": "map"})
        elif PUBLIC_LIBRARY_SITE_RE.search(host) and not any(r["label"] == "Public library" for r in reasons):
            reasons.append({"label": "Public library", "points": 1, "source": "map"})
    if category == "worship" and "." in host and not NOT_OWN_SITE_RE.search(host):
        reasons.append({"label": "Has its own website (established congregation)", "points": 1, "source": "map"})
    if category == "school" and host:
        if DISTRICT_SITE_RE.search(host) or host.endswith(".gov"):
            reasons.append({"label": "On a district or town website (public school)", "points": -1, "source": "map"})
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


TAG_LABELS = {label for _, _, _, label, _ in TAG_RULES}
# Current points for each kept reason, so a changed rule re-weighs reasons already stored.
KEPT_POINTS = {label: points for _, _, points, label, _ in TAG_RULES}
SITE_POINTS = {(cat, label): points for cat, rules in SITE_RULES.items() for _, points, label in rules}


def rescore(name, category, website, reasons):
    """Re-score a stored venue with the current rules. Map tags aren't stored, so reasons that came
    from tags are kept as they were; everything else (name, website address, its pages) is redone,
    except the page reasons, which stay until the site is read again."""
    kept = [{**r, "points": SITE_POINTS.get((category, r.get("label")), KEPT_POINTS.get(r.get("label"), r["points"]))
             if r.get("source") == "site" else KEPT_POINTS.get(r.get("label"), r["points"])}
            for r in (reasons or []) if r.get("source") == "site" or r.get("label") in TAG_LABELS]
    fresh = [r for r in map_signals(name, category, None, website) if r["label"] not in TAG_LABELS]
    return combine(fresh + kept)


def with_site(reasons, site_reasons):
    """Replace the website part of a venue's reasons with a fresh reading of its site."""
    return [r for r in (reasons or []) if r.get("source") != "site"] + list(site_reasons or [])
