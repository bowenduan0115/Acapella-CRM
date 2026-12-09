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
import html as html_lib
import io
import json
import logging
import re
import ssl
import threading
from urllib import robotparser
from urllib.parse import urljoin, urlparse

import requests
import requests.adapters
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
    "domain.org", "address.com", "company.com", "mysite.com", "website.com", "test.com", "email.org",
    "ingest.sentry.io", "wix.com", "shopify.com", "mailchimp.com", "latofonts.com", "typemade.mx",
    "indiantypefoundry.com", "lab6.com", "fontawesome.com", "googlegroups.com",
}
WEB_VENDOR_RE = re.compile(r"\b(website|site|web design|designed|developed|built|powered|hosted|maintained)"
                           r"\s+(by|with)\b|\bweb ?(design|development|developer|master)\b", re.I)
HASH_LOCAL_RE = re.compile(r"[0-9a-f]{16,}")
PLACEHOLDER_LOCALS = {"user", "username", "your-email", "youremail", "your.email", "yourname", "your.name",
                      "firstname.lastname", "first.last", "john.doe", "jane.doe", "johndoe", "janedoe", "xxx"}
# Mailboxes for job seekers and the like: never the way to book a performance.
IGNORED_LOCALS = {"jobs", "job", "careers", "career", "hr", "humanresources", "human.resources", "employment",
                  "recruiting", "recruitment", "resumes", "resume", "hiring", "apply", "billing", "accounts",
                  "accounting", "payroll", "ap", "invoices", "orders", "returns", "unsubscribe", "dmca", "legal",
                  "security", "support", "tech", "techsupport", "helpdesk", "it", "media", "press", "pr"}
IGNORED_PREFIXES = ("noreply", "no-reply", "donotreply", "do-not-reply", "privacy", "abuse", "webmaster", "postmaster")
# General mailboxes most likely to reach someone who books performances.
PREFERRED_PREFIXES = (
    "events", "event", "booking", "bookings", "activities", "activity", "programs", "programming",
    "community", "info", "contact", "hello", "office", "frontdesk", "reception", "admin", "library",
    "manager", "music", "arts", "contactus", "contact-us", "information", "inquiries", "inquiry", "general",
    "mail", "askus", "ask", "reference", "frontoffice", "mainoffice", "welcome", "visit", "visitors", "rentals",
    "privateevents", "private-events", "parties", "party", "catering", "functions", "banquets", "eat", "dine",
)
SKIPPED_LINK_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                         ".zip", ".mp3", ".mp4", ".ics")
# Pages that mention events/programs but never list the right person.
SKIPPED_PAGE_WORDS = ["alumni", "admission", "summer", "camp", "donate", "giving", "news", "blog", "login", "portal",
                      "calendar", "tickets", "shop", "store", "join our team", "careers", "jobs", "employment",
                      "join the team", "work with us", "work for us", "hiring", "apply"]
# Words that make a short line look like a job title.
TITLE_WORDS = ["director", "coordinator", "manager", "teacher", "administrator", "librarian", "specialist",
               "assistant", "associate", "chair", "head", "minister", "organist", "supervisor", "officer",
               "instructor", "educator", "conductor", "principal", "dean", "president", "pastor", "rector",
               "chaplain", "therapist", "leader", "liaison", "professor", "lecturer"]
MAX_EXTRA_PAGES = 6
MAX_SITEMAPS = 3
# Pages most sites have, tried when the homepage menu doesn't link anywhere useful.
COMMON_PATHS = ["/contact", "/contact-us", "/about", "/staff", "/events"]
# Site-builder path prefixes that don't make a page "deeper" (Shopify's /pages/contact, /en/about).
PATH_PREFIXES = {"pages", "page", "p", "en", "en-us", "s", "site", "info", "home"}
MAX_BYTES = 2_000_000
MAX_PDF_BYTES = 5_000_000
MAX_PDF_PAGES = 30
MAX_PDFS = 2
MAX_DISTRICT_PAGES = 2
MAX_RENDERED_PAGES = 4
RENDER_WAIT_MS = 2500
# Browsers running at once across all lookups (each uses ~150 MB of memory).
_render_slots = threading.BoundedSemaphore(3)
# Off-site staff directories worth following from a school's site (district pages).
DISTRICT_HOST_RE = re.compile(r"(k12|school|district|boe|isd|usd|ps\.|\.edu$)", re.I)
VENUE_STOPWORDS = {
    "the", "of", "and", "at", "for", "a", "an", "school", "schools", "elementary", "middle", "high", "academy",
    "magnet", "charter", "community", "public", "library", "branch", "center", "centre", "senior", "living",
    "college", "university", "church", "st", "saint", "inc", "llc", "interdistrict", "intermediate", "learning",
    "memorial", "regional", "new", "upper", "lower", "day", "country",
}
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


def _ignored_domain(domain):
    parts = domain.split(".")
    return any(".".join(parts[i:]) in IGNORED_DOMAINS for i in range(len(parts) - 1))


def _clean(email):
    """A normalized address, or None if it's junk or a mailbox nobody reads."""
    email = (email or "").strip().strip(".").lower()
    email = re.sub(r"^u00[0-9a-f]{2}", "", email)  # "\u003einfo@…" left over from escaped JSON
    if not EMAIL_RE.fullmatch(email):
        return None
    local, _, domain = email.partition("@")
    if email.endswith(IGNORED_SUFFIXES) or _ignored_domain(domain) or local.startswith(IGNORED_PREFIXES):
        return None
    if HASH_LOCAL_RE.fullmatch(local) or local in PLACEHOLDER_LOCALS or local in IGNORED_LOCALS:
        return None  # error-tracker keys ("e081c35a…@…") and template text ("user@…", "your-email@…")
    return email


def _cf_decode(encoded):
    """Cloudflare hides addresses as hex, XORed with the first byte."""
    try:
        data = bytes.fromhex(encoded.strip())
        return bytes(b ^ data[0] for b in data[1:]).decode("utf-8") if len(data) > 1 else None
    except (ValueError, UnicodeDecodeError):
        return None


def _reveal_protected_emails(soup):
    """Put back addresses Cloudflare's "email protection" replaced with scrambled text."""
    for el in soup.select("[data-cfemail]"):
        email = _cf_decode(el.get("data-cfemail", ""))
        if email:
            el.replace_with(email)
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/cdn-cgi/l/email-protection#" in href:
            email = _cf_decode(href.split("#", 1)[1])
            if email:
                a["href"] = "mailto:" + email


def _mailto(href):
    return _clean(href[7:].split("?")[0]) if href.lower().startswith("mailto:") else None


class _LegacyTLS(requests.adapters.HTTPAdapter):
    """For old venue servers that only speak outdated TLS settings (certificates are still checked)."""

    def init_poolmanager(self, *args, **kwargs):
        context = ssl.create_default_context()
        context.set_ciphers("DEFAULT:@SECLEVEL=1")
        context.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        kwargs["ssl_context"] = context
        return super().init_poolmanager(*args, **kwargs)


class _Fetcher:
    """Polite HTTP fetcher (respects robots.txt). Swappable in tests."""

    def __init__(self, user_agent, timeout=10):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self.session.headers["Accept-Language"] = "en-US,en;q=0.9"
        self.timeout = timeout
        self._robots = {}

    def _request(self, url, timeout=None):
        try:
            return self.session.get(url, timeout=timeout or self.timeout, stream=True)
        except requests.exceptions.SSLError:
            # Retry once with older TLS settings, for this host only.
            parsed = urlparse(url)
            self.session.mount(f"https://{parsed.netloc}", _LegacyTLS())
            return self.session.get(url, timeout=timeout or self.timeout, stream=True)

    def allowed(self, url):
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if base not in self._robots:
            rp = robotparser.RobotFileParser()
            try:
                resp = self._request(base + "/robots.txt")
                rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
            except requests.RequestException:
                rp.parse([])
            self._robots[base] = rp
        return self._robots[base].can_fetch(self.session.headers["User-Agent"], url)

    def sitemaps(self, url):
        """Sitemap addresses listed in the site's robots.txt."""
        if not self.allowed(url):
            return []
        parsed = urlparse(url)
        return list(self._robots[f"{parsed.scheme}://{parsed.netloc}"].site_maps() or [])

    def get(self, url):
        if not self.allowed(url):
            return None
        try:
            resp = self._request(url)
            if resp.status_code != 200 or "html" not in resp.headers.get("Content-Type", "html"):
                return None
            content = resp.raw.read(MAX_BYTES, decode_content=True)
            return content.decode(resp.encoding or "utf-8", errors="replace"), resp.url
        except requests.RequestException:
            return None

    def get_sitemap(self, url):
        """A sitemap's XML text, or None."""
        if not self.allowed(url):
            return None
        try:
            resp = self._request(url)
            kind = resp.headers.get("Content-Type", "")
            if resp.status_code != 200 or not ("xml" in kind or "text/plain" in kind):
                return None
            return resp.raw.read(MAX_BYTES, decode_content=True).decode(resp.encoding or "utf-8", errors="replace")
        except requests.RequestException:
            return None

    def get_pdf(self, url):
        """A PDF's bytes (staff lists are often posted as PDFs), or None."""
        if not self.allowed(url):
            return None
        try:
            resp = self._request(url, timeout=self.timeout * 2)
            kind = resp.headers.get("Content-Type", "")
            if resp.status_code != 200 or ("pdf" not in kind and not url.lower().split("?")[0].endswith(".pdf")):
                return None
            data = resp.raw.read(MAX_PDF_BYTES + 1, decode_content=True)
            return data if len(data) <= MAX_PDF_BYTES else None
        except requests.RequestException:
            return None


class _Renderer:
    """Opens pages in a real (headless) browser, for sites that build their staff
    directory with JavaScript after the page loads. Started only when needed;
    use from one thread and close() when done."""

    def __init__(self, user_agent, timeout_ms=15000):
        self.user_agent = user_agent
        self.timeout_ms = timeout_ms
        self._pw = self._browser = None
        self._holding_slot = False

    @staticmethod
    def available():
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except ImportError:
            return False

    def get(self, url):
        try:
            if self._browser is None:
                from playwright.sync_api import sync_playwright

                _render_slots.acquire()
                self._holding_slot = True
                self._pw = sync_playwright().start()
                self._browser = self._pw.chromium.launch()
            page = self._browser.new_page(user_agent=self.user_agent)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                page.wait_for_timeout(RENDER_WAIT_MS)
                return page.content(), page.url
            finally:
                page.close()
        except Exception:  # no browser installed, timeout, crash: just no result
            logging.getLogger(__name__).info("Couldn't render %s", url, exc_info=True)
            return None

    def close(self):
        try:
            if self._browser is not None:
                self._browser.close()
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        finally:
            self._browser = self._pw = None
            if self._holding_slot:
                _render_slots.release()
                self._holding_slot = False


def pdf_text(data):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((p.extract_text() or "") for p in reader.pages[:MAX_PDF_PAGES])


def _text_as_html(text):
    return "<div>" + "<br>".join(html_lib.escape(line) for line in text.splitlines()) + "</div>"


PHONE_RE = re.compile(r"(?<![\d-])(?:\+?1[\s.\-]?)?\(?([2-9]\d{2})\)?[\s.\-]?([2-9]\d{2})[\s.\-]?(\d{4})(?![\d-])")
NOT_PHONE_CONTEXT = re.compile(r"(fax|facsimile|tty|tdd|ext\.?\s*$)", re.I)


def _format_phone(area, exchange, line):
    return f"({area}) {exchange}-{line}"


def page_phones(html):
    """Phone numbers on a page, with a weight: "tel:" links (what the site wants you to dial) count most.
    Fax numbers are left out."""
    soup = BeautifulSoup(html, "html.parser")
    found = {}
    for a in soup.find_all("a", href=True):
        if a["href"].lower().startswith("tel:"):
            m = PHONE_RE.search(a["href"][4:])
            if m:
                number = _format_phone(*m.groups())
                found[number] = found.get(number, 0) + 3
    for m in re.finditer(r'"telephone"\s*:\s*"([^"]+)"', html):  # schema.org data
        hit = PHONE_RE.search(m.group(1))
        if hit:
            number = _format_phone(*hit.groups())
            found[number] = found.get(number, 0) + 2
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(" ")
    for m in PHONE_RE.finditer(text):
        if NOT_PHONE_CONTEXT.search(text[max(0, m.start() - 12):m.start()]):
            continue
        number = _format_phone(*m.groups())
        found[number] = found.get(number, 0) + 1
    return found


def has_contact_form(html):
    """Does the page have a message form (a text box for writing to them), not just a search box?"""
    soup = BeautifulSoup(html, "html.parser")
    for form in soup.find_all("form"):
        if form.get("role") == "search" or "search" in " ".join(form.get("class", [])).lower():
            continue
        if form.find("textarea") is not None:
            return True
    return False


def venue_words(name):
    """Distinctive words of a venue's name ("Fair Haven School" -> ["fair", "haven"])."""
    words = [w for w in re.findall(r"[a-z0-9']+", (name or "").lower()) if w not in VENUE_STOPWORDS and len(w) > 2]
    return words[:3]


def _mentions_venue(text, words):
    if not words:
        return True
    text = text.lower()
    hits = sum(1 for w in words if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", text))
    return hits >= min(2, len(words))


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
    "states", "america", "grade", "grades", "levels", "level", "class", "classes", "lunch", "menu", "bus",
    "routes", "supply", "list", "lists", "forms", "resources", "handbook", "policies", "policy", "parent",
    "parents", "student", "students", "family", "families", "portal", "athletics", "sports",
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
        _reveal_protected_emails(self.soup)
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


def page_contacts(html, category=None, site="", require_words=None):
    """Every address on one page, each with name/role/match/score.
    With require_words (a district-wide directory), only people listed with this venue's name count."""
    page = _Page(html)
    roles = roles_for(category)
    banned = _not_name_words()
    found, vendors = {}, set()
    for email, el in page.locations():
        context = page.context(email, el)
        if require_words is not None and not _mentions_venue(context, require_words):
            continue
        if site and _registrable(email.split("@")[1]) != site and WEB_VENDOR_RE.search(context):
            vendors.add(email)  # "Website by Studio SG · feedback@studiosg.com": the web designer, not the venue
            continue
        info = _describe(email, context, roles, site, banned)
        if email not in found or info["score"] > found[email]["score"] or (
                info["score"] == found[email]["score"] and info["name"] and not found[email]["name"]):
            found[email] = info
    if require_words is not None:
        return list(found.values())
    # Addresses we couldn't place (e.g. only inside a script) still count, without context.
    return [found.get(e) or _describe(e, "", roles, site, banned) for e in page.emails
            if e in found or e not in vendors]


def extract_emails(html):
    """All plausible email addresses in a page (mailto links + visible text)."""
    return _Page(html).emails


# Page names that are worth reading even deep in a site (unlike "events", which there means one event).
DEEP_PAGE_HINTS = [h for h in GENERAL_HINTS + DIRECTORY_HINTS if h not in ("events", "visit", "about", "people", "team")] + [
    "contact us", "about us", "our team"]


def _link_score(label, parsed, roles):
    """How promising a page looks from its link text and address (0 = skip).
    Role pages first (e.g. "Choir", "Life Enrichment"), then staff directories (where
    names and titles live), then related pages, then contact/about pages."""
    if _find_phrase(label, roles["best"]):
        score = 4
    elif _find_phrase(label, DIRECTORY_HINTS):
        score = 3
    elif _find_phrase(label, roles["good"]):
        score = 2
    elif _find_phrase(label, GENERAL_HINTS):
        score = 1
    else:
        return 0
    if score < 4 and _find_phrase(label, AVOID_ROLES + SKIPPED_PAGE_WORDS):
        return 0
    segments = [p for p in parsed.path.split("/") if p and p.lower() not in PATH_PREFIXES]
    if score <= 2 and len(segments) > 1:
        # e.g. /events/gingerbread-party: one event, not the events page. But /about-us/contact-us is fine.
        last = re.sub(r"[-_.]+", " ", segments[-1]).lower()
        if not _find_phrase(last, DEEP_PAGE_HINTS):
            return 0
    return score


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
        score = _link_score(_label(a, parsed), parsed, roles)
        if not score:
            continue
        seen.add(url.rstrip("/"))
        scored.append((score, url))
    scored.sort(key=lambda pair: -pair[0])  # stable: page order breaks ties
    return [url for _, url in scored[:MAX_EXTRA_PAGES]]


def _label(a, parsed):
    return re.sub(r"[-_/.?=&]+", " ", a.get_text(" ") + " " + parsed.path + " " + parsed.query).lower()


LOC_RE = re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", re.I)


def sitemap_links(fetcher, base_url, category=None, skip=()):
    """Promising pages listed in the site's sitemap. Finds pages a JavaScript menu hides."""
    get_sitemap = getattr(fetcher, "get_sitemap", None)
    if get_sitemap is None:
        return []
    parsed_base = urlparse(base_url)
    root = f"{parsed_base.scheme}://{parsed_base.netloc}"
    site = _registrable(parsed_base.netloc)
    listed = getattr(fetcher, "sitemaps", lambda url: [])(base_url)
    queue = list(dict.fromkeys(listed + [root + "/sitemap.xml"]))[:2]
    roles = roles_for(category)
    pages, fetched = [], 0
    while queue and fetched < MAX_SITEMAPS:
        text = get_sitemap(queue.pop(0))
        fetched += 1
        if not text:
            continue
        locs = LOC_RE.findall(text)
        if "<sitemapindex" in text.lower():
            # An index of sitemaps (WordPress, Wix, Shopify): the one listing ordinary pages.
            children = sorted(locs, key=lambda u: (not re.search(r"page", u, re.I), bool(re.search(r"post|product|blog|news|event|tag|categor|author", u, re.I))))
            queue = children[:MAX_SITEMAPS - fetched] + queue
            continue
        pages.extend(locs)
    skip = {u.rstrip("/") for u in skip}
    scored = []
    for url in dict.fromkeys(pages):
        parsed = urlparse(url)
        if _registrable(parsed.netloc) != site or url.rstrip("/") in skip or parsed.path.lower().endswith(SKIPPED_LINK_SUFFIXES):
            continue
        label = re.sub(r"[-_/.?=&]+", " ", parsed.path + " " + parsed.query).lower()
        score = _link_score(label, parsed, roles)
        if score:
            scored.append((score, url))
    scored.sort(key=lambda pair: -pair[0])
    return [url for _, url in scored[:MAX_EXTRA_PAGES]]


def pdf_links(html, base_url, category=None):
    """PDFs that look like staff lists ("Faculty & Staff Directory.pdf"), on any host."""
    soup = BeautifulSoup(html, "html.parser")
    roles = roles_for(category)
    links = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"]).split("#")[0]
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.path.lower().endswith(".pdf") or url in links:
            continue
        label = _label(a, parsed)
        if _find_phrase(label, DIRECTORY_HINTS + roles["best"]) and not _find_phrase(label, AVOID_ROLES + SKIPPED_PAGE_WORDS):
            links.append(url)
    return links[:MAX_PDFS]


def district_links(html, base_url):
    """A school site's links to its district's staff directory (another site)."""
    soup = BeautifulSoup(html, "html.parser")
    site = _registrable(urlparse(base_url).netloc)
    links = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"]).split("#")[0]
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or _registrable(parsed.netloc) == site or url in links:
            continue
        if not DISTRICT_HOST_RE.search(parsed.netloc):
            continue
        label = _label(a, parsed)
        if _find_phrase(label, ["staff directory", "directory", "faculty", "staff"]):
            links.append(url)
    return links[:MAX_DISTRICT_PAGES]


# --- People named without an email, and the site's email format -----------------------

MAX_PEOPLE = 3
EMAIL_FORMATS = {
    "first.last": lambda f, l: f"{f}.{l}", "flast": lambda f, l: f"{f[0]}{l}", "firstl": lambda f, l: f"{f}{l[0]}",
    "last.f": lambda f, l: f"{l}.{f[0]}", "lastf": lambda f, l: f"{l}{f[0]}", "first_last": lambda f, l: f"{f}_{l}",
    "f.last": lambda f, l: f"{f[0]}.{l}", "firstlast": lambda f, l: f"{f}{l}", "last.first": lambda f, l: f"{l}.{f}",
    "first": lambda f, l: f, "last": lambda f, l: l,
}


UNMISTAKABLE_FORMATS = {"first.last", "first_last", "last.first"}


def _name_parts(name):
    words = [re.sub(r"[^a-z]", "", w.lower()) for w in (name or "").split()
             if not re.fullmatch(HONORIFIC, w, re.I)]
    words = [w for w in words if w]
    return (words[0], words[-1]) if len(words) >= 2 else None


def email_format(contacts, site):
    """The site's address format ("first.last", "flast"…), if at least two named people show it."""
    votes = {}
    for c in contacts:
        parts = _name_parts(c.get("name"))
        local, _, domain = c["email"].partition("@")
        if not parts or _registrable(domain) != site:
            continue
        for key, build in EMAIL_FORMATS.items():
            if build(*parts) == local:
                votes[key] = votes.get(key, 0) + 1
    best = max(votes.items(), key=lambda kv: kv[1], default=(None, 0))
    if best[1] >= 2:
        return best[0]
    # One example is enough for a format that spells out both names ("jennifer_obrien").
    return best[0] if best[1] == 1 and best[0] in UNMISTAKABLE_FORMATS else None


def named_people(html, category):
    """People listed with the job we're after but no email ("Chrissy Whalen — Vocal Music Teacher")."""
    roles = roles_for(category)
    banned = _not_name_words()
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    lines = [" ".join(line.split()) for line in soup.get_text("\n").splitlines()]
    lines = [line for line in lines if line]
    found = []
    for i, line in enumerate(lines):
        if len(line) > 90 or "@" in line or not _find_phrase(line, roles["best"]):
            continue
        segments = [seg.strip(" .,:;-–—|·•*") for seg in _split_segments(line)]
        titles = [seg for seg in segments if _is_title(seg) and _find_phrase(seg, roles["best"])]
        if not titles or _find_phrase(titles[0], AVOID_ROLES):
            continue
        name = next((n for n in (_looks_like_name(seg, banned) for seg in segments) if n), None)
        if name is None:  # name on its own line just before or after the title
            for j in (i - 1, i + 1):
                if 0 <= j < len(lines) and len(lines[j]) <= 40:
                    name = _looks_like_name(lines[j], banned)
                    if name:
                        break
        if name and all(p["name"].lower() != name.lower() for p in found):
            found.append({"name": name, "role": titles[0]})
    return found


def rank_contacts(contacts):
    return sorted(contacts, key=lambda c: -c["score"])


def _homepage_variants(url):
    """The venue's address, then the same with/without "www.", then (for a page that may have moved)
    the site's homepage. District sites are left out: their homepage isn't about this school."""
    parsed = urlparse(url)
    host = parsed.netloc
    other = host[4:] if host.startswith("www.") else "www." + host
    variants = [url, parsed._replace(netloc=other).geturl()]
    if parsed.path.strip("/") and not DISTRICT_HOST_RE.search(host):
        variants += [f"{parsed.scheme}://{host}/", f"{parsed.scheme}://{other}/"]
    return variants


def _bare_host(host):
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


FORM_PAGE_GOOD = ["contact", "event", "private", "party", "parties", "booking", "book", "host", "inquir", "enquir",
                  "catering", "reach", "connect", "touch", "request", "rental", "rent", "function", "banquet"]
FORM_PAGE_BAD = ["apply", "application", "career", "job", "employ", "hiring", "volunteer", "donat", "give", "giving",
                 "newsletter", "subscribe", "login", "register", "registration", "enroll", "admission", "feedback",
                 "survey", "complaint", "order", "reservation", "gift", "review", "news", "blog", "post"]


def _form_rank(page_url):
    """How likely a form on this page is for general messages: 2 contact/events, 1 other, None never."""
    path = urlparse(page_url).path.lower()
    if any(w in path for w in FORM_PAGE_BAD):
        return None
    return 2 if any(w in path for w in FORM_PAGE_GOOD) else 1


def _fingerprint(html):
    text = re.sub(r"\s+", " ", BeautifulSoup(html, "html.parser").get_text(" "))
    return len(text) // 50, text[:2000]


def find_site(website, category=None, fetcher=None, renderer=None, venue_name=None):
    """Read the venue's site and return {"contacts": ranked contacts, "contact_form": url or None}.

    Contacts: [{"email", "name", "role", "match": "best"|"good"|""}, ...]. Reads the homepage and its
    most promising pages; staff-list PDFs; for schools, the district's staff directory (keeping only
    people listed with this school's name). If that finds nobody matching, and a `renderer` is given,
    pages are opened again in a real browser, for directories built with JavaScript.
    """
    empty = {"contacts": [], "contact_form": None, "phone": None, "people": []}
    url = _normalize_url(website)
    if not url:
        return empty
    fetcher = fetcher or _Fetcher(user_agent())
    found, order = {}, []
    state = {"form": None, "form_rank": -1}
    fallback = []
    phones = {}
    people = []
    words = venue_words(venue_name)
    start_path = urlparse(url).path.rstrip("/")
    if start_path.lower().endswith((".htm", ".html", ".php", ".asp", ".aspx")) and "/" not in start_path.strip("/"):
        start_path = ""  # e.g. /hartford.htm: a page at the site's top level, not a section

    def merge(contacts):
        for c in contacts:
            old = found.get(c["email"])
            if old is None:
                order.append(c["email"])
            if old is None or c["score"] > old["score"] or (c["score"] == old["score"] and c["name"] and not old["name"]):
                found[c["email"]] = c

    def read(html, page_url, site):
        # A venue that lives inside a bigger site (a school's pages on its district's site, a library
        # on a college site): pages outside its own section only count for people listed with its name.
        parsed_page = urlparse(page_url)
        outside = (bool(start_path) and not parsed_page.path.startswith(start_path)) or (
            _bare_host(parsed_page.netloc) != state["host"])  # e.g. the town's site next to the school's
        contacts = page_contacts(html, category, site, require_words=words if outside and words else None)
        merge(contacts)
        if outside and words and not DISTRICT_HOST_RE.search(parsed_page.netloc):
            # The organization's general mailbox (a library system's "contactus@"), in case
            # nothing turns up for this branch. Not for school districts: that isn't the school.
            fallback.extend(c for c in page_contacts(html, category, site)
                            if c["email"].split("@")[0] in PREFERRED_PREFIXES and _registrable(c["email"].split("@")[1]) == site)
        if not outside:
            for number, weight in page_phones(html).items():
                phones[number] = phones.get(number, 0) + weight
            for person in named_people(html, category):
                if all(p["name"].lower() != person["name"].lower() for p in people):
                    people.append(person)
        rank = _form_rank(page_url)
        if rank is not None and (state["form"] is None or rank > state["form_rank"]) and has_contact_form(html):
            state["form"], state["form_rank"] = page_url, rank
        return len(contacts)

    page = None
    for attempt in _homepage_variants(url):
        page = fetcher.get(attempt)
        if page is not None:
            if attempt != url and urlparse(attempt).path.rstrip("/") != start_path:
                start_path = ""  # the venue's own page is gone; the site's homepage stands in for it
            break
    rendered_home = False
    if page is None and renderer is not None:
        page, rendered_home = renderer.get(url), True
    if page is None:
        return empty
    html, final_url = page
    site = _registrable(urlparse(final_url).netloc)
    name_words = words or [w for w in re.findall(r"[a-z]+", (venue_name or "").lower())
                           if len(w) > 2 and w not in ("the", "and", "for")]
    if site != _registrable(urlparse(url).netloc) and name_words and not _mentions_venue(
            BeautifulSoup(html, "html.parser").get_text(" "), name_words):
        # The address now leads somewhere else entirely (a lapsed domain bought by a shop, say):
        # nothing there is about this venue.
        return empty
    state["host"] = _bare_host(urlparse(final_url).netloc)
    home_count = read(html, final_url, site)

    links = contact_links(html, final_url, category)
    if len(links) < 2:
        # Menus built with JavaScript (or no menu): find pages through the sitemap, then common addresses.
        links += [l for l in sitemap_links(fetcher, final_url, category, skip=[final_url] + links) if l not in links]
        if not start_path:
            root = "{0.scheme}://{0.netloc}".format(urlparse(final_url))
            links += [root + p for p in COMMON_PATHS if not any(urlparse(l).path.rstrip("/").lower() == p for l in links)]
        links = links[:MAX_EXTRA_PAGES + 2]
    home_fingerprint = _fingerprint(html)
    # Pages that showed (almost) nobody: candidates for a second look in a real browser.
    empty_pages = [] if home_count > 1 or rendered_home else [final_url]
    for link in links:
        extra = fetcher.get(link)
        if extra is not None and _fingerprint(extra[0]) == home_fingerprint:
            continue  # the site answers every address with its homepage
        if extra is None or read(extra[0], extra[1] if len(extra) > 1 else link, site) <= 1:
            empty_pages.append(link)

    get_pdf = getattr(fetcher, "get_pdf", None)
    if get_pdf is not None:
        for link in pdf_links(html, final_url, category):
            data = get_pdf(link)
            if data:
                try:
                    merge(page_contacts(_text_as_html(pdf_text(data)), category, site))
                except Exception:  # unreadable PDF
                    logging.getLogger(__name__).info("Couldn't read PDF %s", link, exc_info=True)

    if category == "school":
        for link in district_links(html, final_url):
            extra = fetcher.get(link)
            if extra:
                merge(page_contacts(extra[0], category, site, require_words=words or None))

    nobody_matched = not any(c["match"] for c in found.values())
    if renderer is not None and nobody_matched:
        rendered = 0
        # Staff/role pages first (most likely to list people), the homepage last.
        targets = list(dict.fromkeys([p for p in empty_pages if p != final_url] + [p for p in empty_pages if p == final_url]))
        if not links and not rendered_home:
            # Menus built with JavaScript: the static homepage showed no useful links. Look again.
            home = renderer.get(final_url)
            rendered += 1
            if home is None:
                targets = []  # the site won't load in a browser (slow or blocking): don't keep trying
            else:
                read(home[0], home[1], site)
                targets += [l for l in contact_links(home[0], home[1], category) if l not in targets]
        for link in targets:
            if rendered >= MAX_RENDERED_PAGES:
                break
            if link == final_url and rendered_home:
                continue
            got = renderer.get(link)
            rendered += 1
            if got is None:
                break  # slow or blocking site: one failure is enough
            read(got[0], got[1], site)

    if not found and fallback:
        merge(fallback[:2])
    ranked = rank_contacts([found[e] for e in order])
    contacts = [{k: c[k] for k in ("email", "name", "role", "match")} for c in ranked]
    return {"contacts": contacts, "contact_form": state["form"],
            "phone": max(phones, key=phones.get) if phones else None,
            "people": _people_to_ask_for(people, contacts, site)}


def _people_to_ask_for(people, contacts, site):
    """Named people we have no email for (unless they're already a matched contact), with a likely
    address when the site's format is clear. Only worth it when nobody matching has an email."""
    if any(c["match"] == "best" for c in contacts):
        return []
    have = {(c.get("name") or "").lower() for c in contacts}
    fmt = email_format(contacts, site)
    out = []
    for p in people:
        if p["name"].lower() in have:
            continue
        parts = _name_parts(p["name"])
        likely = f"{EMAIL_FORMATS[fmt](*parts)}@{site}" if fmt and parts else ""
        out.append({"name": p["name"], "role": p["role"], "likely_email": likely})
    return out[:MAX_PEOPLE]


def find_contacts(website, category=None, fetcher=None, renderer=None, venue_name=None):
    """Ranked contacts found on the venue's site (see find_site)."""
    return find_site(website, category, fetcher, renderer, venue_name)["contacts"]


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


def lookup(website, category=None, user_agent=None, render=False, venue_name=None):
    """Thread-safe lookup for one website (no app context needed).
    Returns {"contacts": [...], "contact_form": url or None}; empty on any error."""
    fetcher = _Fetcher(user_agent or "AcappellaCRM/1.0")
    renderer = _Renderer(user_agent or "AcappellaCRM/1.0") if render and _Renderer.available() else None
    if renderer is not None:
        # Respect robots.txt in the browser too.
        get = renderer.get
        renderer.get = lambda url: get(url) if fetcher.allowed(url) else None
    try:
        result = find_site(website, category=category, fetcher=fetcher, renderer=renderer, venue_name=venue_name)
        return {"contacts": normalize_candidates(result["contacts"]), "contact_form": result["contact_form"],
                "phone": result.get("phone"), "people": result.get("people") or []}
    except Exception:  # never let one bad site break a batch
        logging.getLogger(__name__).exception("Email lookup failed for %s", website)
        return {"contacts": [], "contact_form": None, "phone": None, "people": []}
    finally:
        if renderer is not None:
            renderer.close()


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
    if fetcher is not None:  # tests
        try:
            result = find_site(lead["website"], category=lead["category"], fetcher=fetcher, venue_name=lead["name"])
        except Exception:
            current_app.logger.exception("Email lookup failed for lead %s", lead_id)
            result = {"contacts": [], "contact_form": None, "phone": None}
    else:
        result = lookup(lead["website"], lead["category"], user_agent(),
                        render=current_app.config.get("RENDER_PAGES", True), venue_name=lead["name"])
    if result.get("contact_form"):
        execute("UPDATE leads SET contact_form_url = ? WHERE id = ?", (result["contact_form"], lead_id))
    if result.get("phone"):
        execute("UPDATE leads SET phone = ? WHERE id = ? AND COALESCE(phone, '') = ''", (result["phone"], lead_id))
    save_people(lead_id, result.get("people"))
    return apply_candidates(lead_id, normalize_candidates(result["contacts"]), user_id=user_id)


def save_people(lead_id, people):
    """Keep the people a lookup named (replacing an older list only with a non-empty one)."""
    if people:
        execute("UPDATE leads SET people = ? WHERE id = ?", (json.dumps(people), lead_id))


def stored_people(row):
    try:
        return json.loads(row["people"]) if row["people"] else []
    except (ValueError, IndexError, KeyError):
        return []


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
