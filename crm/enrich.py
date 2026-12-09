"""Find a contact email for a lead by reading its public website.

Map data almost never includes email addresses, so this visits the lead's
homepage and up to a few more pages on the same site (staff directories,
music or activities pages, contact pages), collects every email address it
can see, and ranks them.

Ranking looks at *who* an address belongs to, not just how it's spelled: for
each email it reads the text around it on the page (typically a staff
directory entry like "Maria Lopez · Choir Director · mlopez@school.org") and
checks the job title against the roles wanted for that venue type
(`contact_roles.py`). A choir teacher at a school or a life enrichment
director at a retirement community beats a general info@ inbox. The person's
name and title are saved on the lead when found.

It respects robots.txt and only looks at a handful of pages per site.
"""
import json
import logging
import re
from urllib import robotparser
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Comment
from flask import current_app

from . import activity
from .contact_roles import AVOID_ROLES, DIRECTORY_HINTS, GENERAL_HINTS, roles_for
from .db import execute, now_iso, query

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}")
OBFUSCATIONS = [
    (re.compile(r"\s*[\[\(\{]\s*at\s*[\]\)\}]\s*", re.I), "@"),
    (re.compile(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", re.I), "."),
]
IGNORED_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".pdf")
IGNORED_DOMAINS = {
    "example.com", "example.org", "domain.com", "email.com", "yourdomain.com", "yoursite.com",
    "sentry.io", "wixpress.com", "sentry-next.wixpress.com", "squarespace.com", "godaddy.com",
}
IGNORED_PREFIXES = ("noreply", "no-reply", "donotreply", "do-not-reply", "privacy", "abuse", "webmaster", "postmaster")
# General mailboxes most likely to reach someone who books performances.
PREFERRED_PREFIXES = (
    "events", "event", "booking", "bookings", "activities", "activity", "programs", "programming",
    "community", "info", "contact", "hello", "office", "frontdesk", "reception", "admin", "library",
    "manager", "music", "arts",
)
SKIPPED_LINK_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                         ".zip", ".mp3", ".mp4", ".ics")
# Pages that mention events/programs but never list the right person.
SKIPPED_PAGE_WORDS = ["alumni", "admission", "summer", "camp", "donate", "giving", "news", "blog", "login", "portal",
                      "calendar", "tickets", "shop", "store"]
# Words that make a short line look like a job title.
TITLE_WORDS = ["director", "coordinator", "manager", "teacher", "administrator", "librarian", "specialist",
               "assistant", "associate", "chair", "head", "minister", "organist", "supervisor", "officer",
               "instructor", "educator", "conductor", "principal", "dean", "president", "pastor", "rector",
               "chaplain", "therapist", "leader", "liaison", "professor", "lecturer"]
MAX_EXTRA_PAGES = 6
MAX_BYTES = 2_000_000
CARD_MAX_CHARS = 500  # a staff "card" (name, title, email) is short; longer means we've climbed too far

# Points used to rank addresses (higher = better).
SCORE_SAME_SITE = 3
SCORE_PREFERRED_PREFIX = 2
SCORE_BEST_ROLE = 8
SCORE_GOOD_ROLE = 4
SCORE_AVOID_ROLE = -5
SCORE_DECISION_MAKER = 1  # no role match, but a director/manager is a better guess than other staff
DECISION_MAKER_WORDS = ["director", "manager", "coordinator", "head", "principal"]
MATCH_RANK = {"best": 2, "good": 1, "": 0}


def _registrable(host):
    parts = (host or "").lower().split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host or ""


def _normalize_url(url):
    url = (url or "").strip()
    if not url:
        return None
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url


def _deobfuscate(text):
    for pattern, replacement in OBFUSCATIONS:
        text = pattern.sub(replacement, text)
    return text


def _clean(email):
    """A normalized address, or None if it's junk or a mailbox nobody reads."""
    email = (email or "").strip().strip(".").lower()
    if not EMAIL_RE.fullmatch(email):
        return None
    local, _, domain = email.partition("@")
    if email.endswith(IGNORED_SUFFIXES) or domain in IGNORED_DOMAINS or local.startswith(IGNORED_PREFIXES):
        return None
    return email


def _mailto(href):
    return _clean(href[7:].split("?")[0]) if href.lower().startswith("mailto:") else None


class _Fetcher:
    """Polite HTTP fetcher (respects robots.txt). Swappable in tests."""

    def __init__(self, user_agent, timeout=10):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self.timeout = timeout
        self._robots = {}

    def allowed(self, url):
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if base not in self._robots:
            rp = robotparser.RobotFileParser()
            try:
                resp = self.session.get(base + "/robots.txt", timeout=self.timeout)
                rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
            except requests.RequestException:
                rp.parse([])
            self._robots[base] = rp
        return self._robots[base].can_fetch(self.session.headers["User-Agent"], url)

    def get(self, url):
        if not self.allowed(url):
            return None
        try:
            resp = self.session.get(url, timeout=self.timeout, stream=True)
            if resp.status_code != 200 or "html" not in resp.headers.get("Content-Type", "html"):
                return None
            content = resp.raw.read(MAX_BYTES, decode_content=True)
            return content.decode(resp.encoding or "utf-8", errors="replace"), resp.url
        except requests.RequestException:
            return None


# --- Matching job titles -------------------------------------------------------

_PHRASE_CACHE = {}


def _phrase_re(phrase):
    if phrase not in _PHRASE_CACHE:
        body = r"\s+".join(re.escape(w) for w in phrase.split())
        _PHRASE_CACHE[phrase] = re.compile(rf"(?<![a-z]){body}(?![a-z])", re.I)
    return _PHRASE_CACHE[phrase]


def _find_phrase(text, phrases):
    """The first phrase (longest first) found in text as whole words, or None."""
    for phrase in sorted(phrases, key=len, reverse=True):
        if _phrase_re(phrase).search(text):
            return phrase
    return None


def _local_part_matches(local, phrases):
    """Does the address itself name the role? e.g. choir@, lifeenrichment@, music.dept@"""
    words = re.sub(r"[._\-+0-9]+", " ", local)
    if _find_phrase(words, phrases):
        return True
    compact = re.sub(r"[^a-z]", "", local)
    return any(len(p.replace(" ", "")) >= 5 and p.replace(" ", "") in compact for p in phrases)


# --- Reading names ---------------------------------------------------------------

HONORIFIC = r"(?:Mr|Mrs|Ms|Miss|Mx|Dr|Rev|Fr|Sr|Br|Prof)\.?"
NAME_WORD = r"[A-Z][A-Za-z'’\-]+"
NAME_RE = re.compile(rf"(?:{HONORIFIC}\s+{NAME_WORD}(?:\s+{NAME_WORD})?"
                     rf"|{NAME_WORD}(?:\s+[A-Z]\.)?(?:\s+{NAME_WORD}){{1,2}})")
NOT_NAME_WORDS = {
    "school", "schools", "high", "middle", "elementary", "academy", "library", "libraries", "office", "department",
    "dept", "center", "centre", "contact", "email", "e-mail", "phone", "tel", "fax", "staff", "directory", "faculty",
    "main", "front", "desk", "home", "about", "us", "our", "the", "and", "of", "for", "to", "community", "living",
    "senior", "assisted", "care", "village", "church", "fine", "arts", "art", "music", "events", "event", "news",
    "calendar", "read", "more", "click", "here", "send", "message", "view", "profile", "bio", "website", "new",
    "north", "south", "east", "west", "saint", "st", "city", "county", "town",  # (not Park/Hill/Hall: surnames)
    "valley", "heights", "springs", "university", "college", "public", "district", "board", "services",
    "service", "room", "building", "campus", "street", "avenue", "road", "suite", "hours", "welcome",
    "director", "coordinator", "manager", "teacher", "assistant", "president", "principal", "chair", "head",
    "program", "programs", "information", "general", "inquiries", "questions", "team", "member", "members",
    "first", "last", "name", "your", "full", "required", "submit", "subscribe", "sign", "log", "learn", "find",
    "get", "join", "support", "give", "apply", "now", "today", "upcoming", "all", "file", "upload", "united",
    "online", "consultations", "consultation", "text", "chat", "ask", "please", "completed", "certification",
    "schedule", "research", "appointment", "appointments", "book", "reserve", "request", "register", "visit",
    "states", "america",
}


def _not_name_words():
    from .contact_roles import TARGET_ROLES
    words = set(NOT_NAME_WORDS)
    for roles in TARGET_ROLES.values():
        for phrase in roles.get("best", []) + roles.get("good", []):
            words.update(phrase.split())
    for phrase in AVOID_ROLES:
        words.update(phrase.split())
    return words


def _looks_like_name(segment, banned):
    segment = segment.strip(" .,:;-–—|·•()[]")
    if not segment or len(segment) > 40 or any(ch.isdigit() for ch in segment) or "@" in segment:
        return None
    if not NAME_RE.fullmatch(segment):
        return None
    words = [w.strip(".").lower() for w in segment.split()]
    if any(w in banned for w in words):
        return None
    return segment


def _split_segments(line):
    return [s for s in re.split(r"\s*(?:[,|•·:;()]|\s[-–—]\s)\s*", line) if s.strip()]


# --- Finding each email's surrounding text -------------------------------------

def _emails_in_text(text):
    return {e for e in (_clean(m) for m in EMAIL_RE.findall(_deobfuscate(text))) if e}


class _Page:
    def __init__(self, html):
        self.soup = BeautifulSoup(html, "html.parser")
        # Collect every address first (including ones only in scripts), like before.
        self.emails = []
        for a in self.soup.find_all("a", href=True):
            self._add(_mailto(a["href"]))
        for e in EMAIL_RE.findall(_deobfuscate(self.soup.get_text(" "))):
            self._add(_clean(e))
        for tag in self.soup(["script", "style", "noscript", "template"]):
            tag.decompose()
        self._text = {}
        self._count = {}

    def _add(self, email):
        if email and email not in self.emails:
            self.emails.append(email)

    def text(self, el):
        key = id(el)
        if key not in self._text:
            self._text[key] = _deobfuscate(el.get_text("\n"))
        return self._text[key]

    def count(self, el):
        """How many different addresses an element contains."""
        key = id(el)
        if key not in self._count:
            found = _emails_in_text(self.text(el))
            anchors = el.find_all("a", href=True) + ([el] if el.name == "a" and el.get("href") else [])
            found.update(e for e in (_mailto(a["href"]) for a in anchors) if e)
            self._count[key] = len(found)
        return self._count[key]

    def locations(self):
        """(email, element) for every visible place an address appears."""
        for a in self.soup.find_all("a", href=True):
            email = _mailto(a["href"])
            if email:
                yield email, a
        for s in self.soup.find_all(string=True):
            if isinstance(s, Comment) or s.parent is None:
                continue
            for e in _emails_in_text(str(s)):
                yield e, s.parent

    def _before(self, el, email):
        """In a block listing several people, the text between the previous address and this one."""
        text = self.text(el)
        lower = text.lower()
        i = lower.find(email)
        if i < 0:
            i = lower.find(email.split("@")[0])
        if i < 0:
            return text[:300]
        start = max(0, i - 160)
        before = list(EMAIL_RE.finditer(text, start, i))
        if before:
            start = before[-1].end()
        # Stop at the address itself: the label comes first ("Choir: Ms. Rivera, arivera@…"
        # or "Director / Susan Griffiths / sgriffiths@…"); what follows is about someone else.
        return text[start:i + len(email)]

    def context(self, email, el):
        """The text of the smallest block around this email that's about one person."""
        if self.count(el) > 1:
            return self._before(el, email)
        card = el
        while card.parent is not None and card.parent.name not in ("body", "html", "[document]"):
            parent = card.parent
            if len(self.text(parent)) > CARD_MAX_CHARS or self.count(parent) > 1:
                break
            card = parent
        text = self.text(card)
        leftover = re.sub(r"[^a-z]", "", text.lower().replace(email, ""))
        parent = card.parent
        if len(leftover) < 3 and parent is not None and parent.name not in ("body", "html", "[document]"):
            # Just the bare address: its name and title are in the surrounding shared block.
            return self._before(parent, email)
        return text


def _is_title(segment):
    """Job titles start or end with the job word: "Events Coordinator", "Head of Library Services".
    A sentence that merely mentions one ("completed a program with the principal") doesn't count."""
    words = [w.strip(".,:;()").lower() for w in segment.split()]
    words = [w for w in words if w]
    if not words or words[0] in {"please", "contact", "email", "call", "for", "the", "a", "an", "our", "your"}:
        return False
    if words[0] in ("assistant", "associate", "interim", "senior", "executive", "acting", "chief") and len(words) > 1:
        words = words[1:]
    return _find_phrase(words[0], TITLE_WORDS) is not None or _find_phrase(words[-1], TITLE_WORDS) is not None


def _describe(email, context, roles, site, banned):
    """Score an address and pull the person's name and title from its context."""
    local, _, domain = email.partition("@")
    lines = [" ".join(line.split()) for line in context.splitlines()]
    lines = [line for line in lines if line]
    flat = " ".join(lines)

    match, phrase = "", None
    for tier in ("best", "good"):
        phrase = _find_phrase(flat, roles[tier])
        if phrase or _local_part_matches(local, roles[tier]):
            match = tier
            break
    avoid = _find_phrase(flat, AVOID_ROLES) or (_local_part_matches(local, AVOID_ROLES) and "avoid")

    score = 0
    if site and _registrable(domain) == site:
        score += SCORE_SAME_SITE
    if local.split(".")[0] in PREFERRED_PREFIXES or local in PREFERRED_PREFIXES:
        score += SCORE_PREFERRED_PREFIX
    score += {"best": SCORE_BEST_ROLE, "good": SCORE_GOOD_ROLE}.get(match, 0)
    if avoid:
        score += SCORE_AVOID_ROLE

    # Title: a short segment with a job-title word ("Choir Director", "Public Services
    # Administrator"), preferring one that names the matched role.
    segments = [seg.strip(" .,:;-–—|·•*") for line in lines for seg in _split_segments(line.replace(email, " "))]
    segments = [seg for seg in segments if seg and not EMAIL_RE.search(seg) and not any(ch.isdigit() for ch in seg)
                and len(seg.split()) <= 7 and len(seg) <= 70]
    titled = [seg for seg in segments if _is_title(seg)]
    if phrase:
        titled = [seg for seg in titled if _phrase_re(phrase).search(seg)] or titled

    # Name: the first "Firstname Lastname" (or "Ms. Lopez") in the entry, since staff
    # entries lead with the name. Only trusted next to a job title: a wrong name would
    # end up in "Hi {{first_name}}" greetings.
    name, role = "", ""
    if titled:
        for seg in segments:
            name = _looks_like_name(seg, banned) or ""
            if name:
                break
        role = next((seg for seg in titled if seg != name), "")
        if name and role.startswith(name):
            role = role[len(name):].strip(" ,:-–—|·•")
        if role.islower():
            role = role.title()

    if role and not match and not avoid and _find_phrase(role, DECISION_MAKER_WORDS):
        score += SCORE_DECISION_MAKER

    return {"email": email, "name": name, "role": role, "match": match, "score": score}


def page_contacts(html, category=None, site=""):
    """Every address on one page, each with name/role/match/score."""
    page = _Page(html)
    roles = roles_for(category)
    banned = _not_name_words()
    found = {}
    for email, el in page.locations():
        info = _describe(email, page.context(email, el), roles, site, banned)
        if email not in found or info["score"] > found[email]["score"] or (
                info["score"] == found[email]["score"] and info["name"] and not found[email]["name"]):
            found[email] = info
    # Addresses we couldn't place (e.g. only inside a script) still count, without context.
    return [found.get(e) or _describe(e, "", roles, site, banned) for e in page.emails]


def extract_emails(html):
    """All plausible email addresses in a page (mailto links + visible text)."""
    return _Page(html).emails


def contact_links(html, base_url, category=None):
    """Pages on the same site worth reading, most promising first."""
    soup = BeautifulSoup(html, "html.parser")
    site = _registrable(urlparse(base_url).netloc)
    roles = roles_for(category)
    scored = []
    seen = {base_url.rstrip("/")}
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"]).split("#")[0]
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or _registrable(parsed.netloc) != site:
            continue
        if url.rstrip("/") in seen or parsed.path.lower().endswith(SKIPPED_LINK_SUFFIXES):
            continue
        label = re.sub(r"[-_/.?=&]+", " ", a.get_text(" ") + " " + parsed.path + " " + parsed.query).lower()
        # Role pages first (e.g. "Choir", "Life Enrichment"), then staff directories (where
        # names and titles live), then related pages, then contact/about pages.
        if _find_phrase(label, roles["best"]):
            score = 4
        elif _find_phrase(label, DIRECTORY_HINTS):
            score = 3
        elif _find_phrase(label, roles["good"]):
            score = 2
        elif _find_phrase(label, GENERAL_HINTS):
            score = 1
        else:
            continue
        if score < 4 and _find_phrase(label, AVOID_ROLES + SKIPPED_PAGE_WORDS):
            continue
        if score <= 2 and len([p for p in parsed.path.split("/") if p]) > 1:
            continue  # e.g. /events/gingerbread-party: one event, not the events page
        seen.add(url.rstrip("/"))
        scored.append((score, url))
    scored.sort(key=lambda pair: -pair[0])  # stable: page order breaks ties
    return [url for _, url in scored[:MAX_EXTRA_PAGES]]


def rank_contacts(contacts):
    return sorted(contacts, key=lambda c: -c["score"])


def find_contacts(website, category=None, fetcher=None):
    """Read the venue's site and return ranked contacts:
    [{"email", "name", "role", "match": "best"|"good"|""}, ...]"""
    url = _normalize_url(website)
    if not url:
        return []
    fetcher = fetcher or _Fetcher(user_agent())
    page = fetcher.get(url)
    if page is None:
        return []
    html, final_url = page
    site = _registrable(urlparse(final_url).netloc)
    found = {}
    order = []

    def merge(contacts):
        for c in contacts:
            old = found.get(c["email"])
            if old is None:
                order.append(c["email"])
            if old is None or c["score"] > old["score"] or (c["score"] == old["score"] and c["name"] and not old["name"]):
                found[c["email"]] = c

    merge(page_contacts(html, category, site))
    for link in contact_links(html, final_url, category):
        extra = fetcher.get(link)
        if extra:
            merge(page_contacts(extra[0], category, site))
    ranked = rank_contacts([found[e] for e in order])
    return [{k: c[k] for k in ("email", "name", "role", "match")} for c in ranked]


def find_emails(website, fetcher=None, category=None):
    """Just the addresses, best first."""
    return [c["email"] for c in find_contacts(website, category=category, fetcher=fetcher)]


def stored_candidates(lead):
    """The lead's saved alternatives as dicts (older saves were plain strings)."""
    try:
        raw = json.loads(lead["email_candidates"]) if lead["email_candidates"] else []
    except ValueError:
        return []
    return [c if isinstance(c, dict) else {"email": c, "name": "", "role": "", "match": ""} for c in raw]


def _already_emailed(lead_id):
    return bool(query(
        "SELECT 1 FROM messages WHERE lead_id = ? AND direction = 'out' "
        "UNION SELECT 1 FROM enrollments WHERE lead_id = ? AND status = 'active' LIMIT 1",
        (lead_id, lead_id), one=True))


def _who(c):
    person = ", ".join(x for x in (c.get("name"), c.get("role")) if x)
    return f"{person} ({c['email']})" if person else c["email"]


def normalize_candidates(candidates):
    return [{"email": c["email"], "name": c.get("name", ""), "role": c.get("role", ""),
             "match": c.get("match", "")} for c in candidates]


def lookup(website, category=None, user_agent=None):
    """Thread-safe lookup for one website (no app context needed): ranked contacts, or [] on any error."""
    fetcher = _Fetcher(user_agent or "AcappellaCRM/1.0")
    try:
        return normalize_candidates(find_contacts(website, category=category, fetcher=fetcher))
    except Exception:  # never let one bad site break a batch
        logging.getLogger(__name__).exception("Email lookup failed for %s", website)
        return []


def user_agent():
    contact = current_app.config.get("OSM_CONTACT_EMAIL")
    return f"AcappellaCRM/1.0 (+{contact})" if contact else "AcappellaCRM/1.0"


def enrich_lead(lead_id, user_id=None, fetcher=None):
    """Look for the right contact on the lead's website and save what's found."""
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    if lead is None:
        return None
    if not lead["website"]:
        if not lead["email"]:
            execute("UPDATE leads SET email_status = 'not_found' WHERE id = ?", (lead_id,))
            activity.log(lead_id, "email_not_found", "No website on file to look for an email", user_id=user_id)
        return []
    try:
        candidates = find_contacts(lead["website"], category=lead["category"], fetcher=fetcher)
    except Exception:  # never let one bad site break a batch
        current_app.logger.exception("Email lookup failed for lead %s", lead_id)
        candidates = []
    return apply_candidates(lead_id, normalize_candidates(candidates), user_id=user_id)


def apply_candidates(lead_id, candidates, user_id=None):
    """Save contacts found on a lead's website: fill in or upgrade its email, keep the rest as alternatives."""
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    if lead is None:
        return None
    emails = [c["email"] for c in candidates]
    if not candidates:
        if not lead["email"]:
            execute("UPDATE leads SET email_status = 'not_found' WHERE id = ?", (lead_id,))
            activity.log(lead_id, "email_not_found", "No email on their website — may need a contact form or phone call", user_id=user_id)
        return []

    best = candidates[0]
    updates = {"email_candidates": json.dumps(candidates)}
    replacing = False
    if not lead["email"]:
        updates.update(email=best["email"], email_status="found")
    elif lead["email_status"] == "found" and best["email"] != lead["email"]:
        # An earlier lookup (or the map) gave e.g. a general inbox; if a better-matched person turned up
        # and nobody has emailed this lead yet, switch. Typed-in or confirmed emails are never changed.
        current = next((c for c in candidates if c["email"] == lead["email"]), {"match": ""})
        if MATCH_RANK[best["match"]] > MATCH_RANK[current["match"]] and not _already_emailed(lead_id):
            updates.update(email=best["email"])
            replacing = True

    if updates.get("email") == best["email"]:
        previous = next((c for c in stored_candidates(lead) if c["email"] == lead["email"]), None)
        auto_contact = not lead["contact_name"] or (previous and previous.get("name") == lead["contact_name"])
        if best["name"] and auto_contact:
            updates["contact_name"] = best["name"]
            updates["contact_role"] = best["role"] or None
        elif best["role"] and not lead["contact_role"]:
            updates["contact_role"] = best["role"]

    updates["updated_at"] = now_iso()
    sets = ", ".join(f"{k} = ?" for k in updates)
    execute(f"UPDATE leads SET {sets} WHERE id = ?", (*updates.values(), lead_id))

    others = len(candidates) - 1
    extra = f" (+{others} other option{'s' if others != 1 else ''})" if others else ""
    if replacing:
        activity.log(lead_id, "email_found", f"Switched to {_who(best)}, found on their website, instead of {lead['email']}{extra}", user_id=user_id)
    elif updates.get("email"):
        activity.log(lead_id, "email_found", f"Found {_who(best)} on their website{extra}", user_id=user_id)
    elif not lead["email_candidates"]:
        activity.log(lead_id, "email_found", f"Found {_who(best)} on their website{extra}; kept {lead['email']}", user_id=user_id)
    else:
        activity.log(lead_id, "email_found", f"Looked again: best match on their website is {_who(best)}{extra}", user_id=user_id)
    return emails


def enrich_many(lead_ids, user_id=None):
    for lead_id in lead_ids:
        enrich_lead(lead_id, user_id=user_id)
