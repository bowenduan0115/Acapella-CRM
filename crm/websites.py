"""Find websites for venues the map lists without one.

OpenStreetMap often has a place's name and address but no website, even when the venue has a
perfectly good one. Without a website the email finder has nothing to read, so the venue ends
up with no email. Two ways to fill the gap, best first:

1. Wikidata (free, no key). Many map entries carry a Wikidata ID; its "official website" is
   used. For a library with none, its library system's website is used (the system runs the
   branches' events), found through the map's operator:wikidata.
2. A web search, if BRAVE_SEARCH_API_KEY is set (Brave Search API: https://brave.com/search/api/).
   Search pages themselves block automated use, so this needs an API key. Every result
   is checked before it's used: it must not be a directory or social site, its pages must name
   the venue, and must mention its street, phone, ZIP code or city. A wrong website would
   give the venue someone else's email, so when in doubt nothing is used.
"""
import logging
import re
import time
from urllib.parse import urlparse

import threading

import requests
from bs4 import BeautifulSoup

from . import enrich

log = logging.getLogger(__name__)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
BRAVE_API = "https://api.search.brave.com/res/v1/web/search"

# Listings, reviews, maps and social media: they're about a venue, not the venue's own site.
NOT_A_VENUE_SITE = re.compile(
    r"(^|\.)(facebook|instagram|twitter|x|linkedin|youtube|tiktok|pinterest|yelp|tripadvisor|yellowpages|"
    r"mapquest|google|goo|apple|bing|wikipedia|wikidata|wikimedia|nextdoor|foursquare|manta|bbb|"
    r"chamberofcommerce|caring|aplaceformom|seniorly|seniorhousingnet|senioradvisor|seniorliving|"
    r"assistedliving|assistedlivingcenter|greatschools|niche|publicschoolreview|privateschoolreview|"
    r"usnews|schooldigger|churchfinder|faithstreet|joinmychurch|mychurchfinder|usachurches|"
    r"mapcarta|waze|birdeye|zillow|apartments|indeed|glassdoor|patch|eventbrite|allevents|meetup|"
    r"medicare|carelistings|cylex|hotfrog|superpages|citysearch|countyoffice|loc8nearme|"
    r"opendatanetwork|bizapedia|dnb|zoominfo|opencorporates|guidestar|causeiq|propublica|charitynavigator|"
    r"findagrave|roadtrippers|wanderlog|restaurantji|menupages|grubhub|doordash|ubereats|opentable|"
    r"libraries|publiclibraries|librarytechnology|amazon|reddit|quora|medium)\.[a-z.]+$",
    re.I)


def _host(url):
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def usable_site(url):
    return bool(url) and url.startswith(("http://", "https://")) and not NOT_A_VENUE_SITE.search(_host(url))


# ---------------------------------------------------------------- Wikidata


def wikidata_websites(qids, user_agent="AcappellaCRM/1.0", session=None):
    """{qid: official website} for the IDs that list one."""
    session = session or requests.Session()
    qids = sorted({q for q in qids if q and re.fullmatch(r"Q\d+", q)})
    found = {}
    for i in range(0, len(qids), 50):
        try:
            resp = session.get(WIKIDATA_API, params={"action": "wbgetentities", "ids": "|".join(qids[i:i + 50]),
                                                     "props": "claims", "format": "json"},
                               headers={"User-Agent": user_agent}, timeout=30)
            entities = resp.json().get("entities", {})
        except (requests.RequestException, ValueError):
            log.warning("Wikidata lookup failed")
            continue
        for qid, entity in entities.items():
            url = _current_website(entity.get("claims", {}).get("P856", []))
            if url and usable_site(url):
                found[qid] = url
    return found


def _current_website(claims):
    """The website a Wikidata item lists now: preferred first, skipping ones with an end date."""
    current = [c for c in claims if c.get("rank") != "deprecated" and "P582" not in (c.get("qualifiers") or {})]
    current.sort(key=lambda c: c.get("rank") != "preferred")
    for c in current:
        value = c.get("mainsnak", {}).get("datavalue", {}).get("value")
        if isinstance(value, str):
            return value
    return None


# ---------------------------------------------------------------- web search


def search_available(config):
    return bool(config.get("BRAVE_SEARCH_API_KEY"))


class RateLimiter:
    """At most one call every `seconds`, across threads."""

    def __init__(self, seconds):
        self.seconds = seconds
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self):
        with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + self.seconds
        if delay > 0:
            time.sleep(delay)


def search_results(query_text, api_key, session=None, limiter=None):
    """Result URLs for a query (Brave Search API), best first."""
    session = session or requests.Session()
    if limiter:
        limiter.wait()
    try:
        resp = session.get(BRAVE_API, params={"q": query_text, "count": 10, "country": "us"},
                           headers={"X-Subscription-Token": api_key, "Accept": "application/json"}, timeout=20)
        if resp.status_code == 429:   # over the plan's rate: wait and try once more
            time.sleep(2)
            if limiter:
                limiter.wait()
            resp = session.get(BRAVE_API, params={"q": query_text, "count": 10, "country": "us"},
                               headers={"X-Subscription-Token": api_key, "Accept": "application/json"}, timeout=20)
        if resp.status_code != 200:
            log.warning("Web search failed (%s)", resp.status_code)
            return []
        return [r["url"] for r in resp.json().get("web", {}).get("results", []) if r.get("url")]
    except (requests.RequestException, ValueError, KeyError):
        log.warning("Web search failed")
        return []


def _street_words(address):
    """Distinctive words of a street address: "1146 University Ave" -> ["university"]."""
    words = re.findall(r"[a-z]+", (address or "").lower())
    common = {"st", "street", "ave", "avenue", "rd", "road", "blvd", "boulevard", "dr", "drive", "ln", "lane",
              "way", "ct", "court", "pl", "place", "pkwy", "parkway", "hwy", "highway", "n", "s", "e", "w",
              "north", "south", "east", "west", "the", "suite", "ste", "unit"}
    return [w for w in words if w not in common and len(w) > 2]


def _digits(phone):
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 10 else None


def site_is_venue(url, place, fetcher):
    """Is this website the venue's own? Its home page (or the page found) must name the venue and
    mention where it is: street, phone, ZIP code, or the city when the domain carries its name."""
    if not usable_site(url):
        return False
    got = fetcher.get(url)
    if got is None:
        return False
    html, final_url = got
    if not usable_site(final_url):
        return False
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ")).lower()
    host = _host(final_url)
    name = place["name"]
    owns = enrich.owns_domain(name, host)
    words = enrich.distinctive_words(name, host)
    title = ((soup.title.string if soup.title and soup.title.string else "") + " " +
             " ".join(h.get_text(" ") for h in soup.find_all(["h1", "h2"])[:4])).lower()
    named = owns or enrich._mentions_venue(title, words) or enrich._mentions_venue(text[:20000], words)
    if not named:
        return False
    street = _street_words(place.get("address"))
    phone = _digits(place.get("phone"))
    page_digits = re.sub(r"\D", "", text)
    located = (
        (street and all(re.search(rf"(?<![a-z]){re.escape(w)}", text) for w in street))
        or (phone and phone in page_digits)
        or (place.get("postcode") and place["postcode"][:5] in text)
    )
    if not located and owns and place.get("city"):
        located = place["city"].lower() in text
    return bool(located)


def searched_before(osm_keys):
    """{osm_key: website or None} for places already searched (each search costs a credit)."""
    from .db import query

    keys = [k for k in osm_keys if k]
    out = {}
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        for row in query(f"SELECT osm_key, website FROM website_searches WHERE osm_key IN ({','.join('?' * len(chunk))})",
                         chunk):
            out[row["osm_key"]] = row["website"]
    return out


def remember_search(osm_key, website):
    from .db import execute, now_iso

    if osm_key:
        execute("INSERT OR REPLACE INTO website_searches (osm_key, searched_at, website) VALUES (?, ?, ?)",
                (osm_key, now_iso(), website))


def searches_this_month():
    from .db import scalar, now_iso

    return scalar("SELECT COUNT(*) FROM website_searches WHERE searched_at >= ?", (now_iso()[:7] + "-01",)) or 0


def search_website(place, api_key, fetcher, session=None, limiter=None):
    """The venue's own website found by a web search, or None."""
    where = " ".join(p for p in (place.get("address"), place.get("city"), place.get("state")) if p)
    results = search_results(f"{place['name']} {where}".strip(), api_key, session=session, limiter=limiter)
    tried = set()
    for url in results:
        host = _host(url)
        if not usable_site(url) or host in tried:
            continue
        tried.add(host)
        if site_is_venue(url, place, fetcher):
            return url
        if len(tried) >= 3:
            break
    return None
