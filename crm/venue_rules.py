"""Which places a map search skips because you'd almost never gig there.

The map lists every place of a type: "senior living" includes home-care agency
offices, "restaurants" include chains that never book live music, "schools"
include driving schools and daycares. Searches check each place against these
rules. Skipped places aren't thrown away: each search shows them under
"skipped" with the reason, and you can still add any of them.

Each rule has:
- "why":        the reason shown on the results page
- "categories": venue types it applies to ("*" = all), keys of constants.LEAD_CATEGORIES
- "names":      words/phrases in the place's name (case-insensitive regex, whole words), and/or
- "tags":       OpenStreetMap tags, as (tag, "=" exact or "~" regex, value); "*" as value = tag present

Edit freely: add a chain you keep seeing, or delete a rule that skips places you want.
"""
import re

RULES = [
    # --- Every venue type ---
    {"why": "Closed or historical", "categories": "*",
     "names": [r"\(historical\)", r"permanently closed", r"\(closed\)", r"\bformer\b"],
     "tags": [("opening_hours", "=", "closed"), ("disused", "=", "yes"), ("abandoned", "=", "yes")]},
    {"why": "Private, no public access", "categories": "*",
     "tags": [("access", "~", "^(private|no)$")]},

    # --- Schools ---
    {"why": "Not a K-12 school (driving, beauty, tutoring, daycare…)", "categories": ["school"],
     "names": [r"driving", r"traffic school", r"truck", r"cdl", r"beauty", r"barber", r"cosmetolog\w*", r"nail",
               r"esthetic\w*", r"massage", r"tutor\w*", r"kumon", r"sylvan", r"mathnasium", r"huntington learning",
               r"test prep", r"kaplan", r"learning cent(er|re)", r"day ?care", r"child ?care", r"pre-?school",
               r"pre-?k", r"nursery", r"early (learning|childhood)", r"head start", r"children'?s house",
               r"job corps", r"swim school", r"martial arts", r"karate", r"taekwondo", r"jiu.?jitsu", r"dance studio",
               r"yoga", r"flight school", r"aviation", r"real estate", r"dog", r"pet", r"language school",
               r"bible institute", r"seminary", r"school of (medicine|law|nursing|management|public health|"
               r"engineering|architecture|divinity|business|dentistry|pharmacy)", r"medical school", r"law school",
               r"nursing school", r"fire (school|academy|training)", r"police academy", r"training (center|academy)",
               r"vocational rehab\w*"]},

    # --- Colleges ---
    {"why": "Not a campus that hosts events (trade school or office)", "categories": ["college"],
     "names": [r"beauty", r"barber", r"cosmetolog\w*", r"driving", r"truck", r"cdl", r"massage", r"nail",
               r"real estate", r"online", r"admissions", r"financial aid", r"registrar", r"bursar", r"police",
               r"parking", r"power plant", r"facilities", r"bookstore", r"boathouse", r"stadium", r"field house"]},

    # --- Libraries ---
    {"why": "Specialist or research library (not public)", "categories": ["library"],
     "names": [r"medical", r"medicine", r"law library", r"legal", r"seed library", r"tool library", r"toy library",
               r"archives?", r"records", r"area files", r"special collections", r"herbarium", r"laboratory",
               r"hospital", r"corporate", r"rare book", r"manuscript"],
     # Campus libraries (a university's own library) rarely host outside groups.
     "tags": [("operator", "~", "(?i)(university|college)"), ("library", "~", "^(academic|research|university)$")]},

    # --- Senior living ---
    {"why": "Home-care agency or office (no residents)", "categories": ["senior_living"],
     "names": [r"home instead", r"visiting angels", r"visiting nurse", r"home ?care", r"home health", r"in-?home",
               r"caregivers?", r"comfort keepers", r"right at home", r"brightstar", r"senior helpers", r"griswold",
               r"home helpers", r"companion care", r"homewatch", r"amada", r"placement", r"a place for mom",
               r"senior care authority", r"staffing", r"pharmacy", r"medical supply", r"hospice", r"homemakers?", r"elderly services"],
     "tags": [("social_facility", "~", "^(outreach|food_bank|soup_kitchen|healthcare)$"),
              ("healthcare", "~", "^(home_care|hospice)$"), ("office", "*", "*")]},

    # --- Restaurants, cafés, bars ---
    {"why": "Chain (rarely books live music)", "categories": ["restaurant", "cafe", "bar"],
     "tags": [("brand", "*", "*"), ("brand:wikidata", "*", "*")],
     "names": [r"starbucks", r"dunkin'?", r"tim hortons", r"panera", r"peet'?s", r"caribou coffee", r"dutch bros",
               r"applebee'?s", r"buffalo wild wings", r"chili'?s", r"tgi friday'?s", r"olive garden", r"red robin",
               r"outback", r"ihop", r"denny'?s", r"chipotle", r"subway", r"mcdonald'?s", r"burger king", r"wendy'?s",
               r"domino'?s", r"pizza hut", r"papa john'?s", r"little caesars", r"panda express", r"taco bell",
               r"chick-fil-a", r"wingstop", r"five guys", r"jersey mike'?s", r"jimmy john'?s", r"cosi"]},
    {"why": "Takeout only", "categories": ["restaurant", "cafe"],
     "tags": [("takeaway", "=", "only")]},
    {"why": "Not a suitable venue", "categories": ["bar"],
     "names": [r"hookah", r"cigar", r"strip", r"gentlemen'?s", r"adult", r"vape", r"smoke shop"]},

    # --- Community centers ---
    {"why": "Private residential clubhouse", "categories": ["community_center"],
     "names": [r"clubhouse", r"pool house", r"leasing", r"condo\w*", r"homeowners?", r"hoa", r"apartments?",
               r"tenants?", r"fitness"]},

    # --- Places of worship ---
    {"why": "Funeral home or cemetery chapel", "categories": ["worship"],
     "names": [r"funeral", r"cemetery", r"mortuary", r"crematory", r"memorial park", r"chapel of rest"]},

    # --- Hospitals ---
    {"why": "Restricted-access or not a hospital", "categories": ["hospital"],
     "names": [r"veterinary", r"animal", r"pet", r"behavioral", r"psychiatric", r"addiction", r"detox",
               r"correctional", r"prison", r"urgent care", r"walk-?in"]},

    # --- Hotels & event venues ---
    {"why": "Budget or chain hotel (rarely hosts events)", "categories": ["event_venue"],
     "names": [r"motel", r"extended stay", r"inn (&|and) suites", r"super 8", r"days inn", r"red roof",
               r"econo ?lodge", r"knights inn", r"rodeway", r"quality inn", r"comfort inn", r"la quinta",
               r"travelodge", r"americas best value", r"budget", r"hampton inn", r"holiday inn express",
               r"fairfield inn", r"courtyard", r"residence inn", r"towneplace", r"homewood suites", r"springhill",
               r"candlewood", r"home2", r"tru by hilton", r"best western", r"microtel", r"sleep inn"]},
]

_compiled = None


def _rules():
    global _compiled
    if _compiled is None:
        _compiled = []
        for rule in RULES:
            names = rule.get("names") or []
            pattern = re.compile(r"(?<![a-z])(?:" + "|".join(names) + r")(?![a-z])", re.I) if names else None
            _compiled.append((rule, pattern))
    return _compiled


def _tag_matches(tags, tag, op, value):
    if tag not in tags:
        return False
    if op == "*" or value == "*":
        return True
    return tags[tag] == value if op == "=" else re.search(value, tags[tag]) is not None


def skip_reason(name, category, tags):
    """Why a search should skip this place, or None to keep it."""
    for rule, pattern in _rules():
        cats = rule.get("categories", "*")
        if cats != "*" and category not in cats:
            continue
        if pattern is not None and pattern.search(name or ""):
            return rule["why"]
        if any(_tag_matches(tags, *t) for t in rule.get("tags") or []):
            return rule["why"]
    return None
