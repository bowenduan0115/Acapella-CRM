"""Find a contact email for a lead by reading its public website.

Map data almost never includes email addresses, so this visits the lead's
homepage (and up to a few "contact"/"about"/"events" pages), collects any
email addresses it can see, and ranks them. It respects robots.txt and only
looks at a handful of pages per site.
"""
import json
import re
from urllib import robotparser
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from flask import current_app

from . import activity
from .db import execute, query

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
# Mailboxes most likely to reach someone who books performances.
PREFERRED_PREFIXES = (
    "events", "event", "booking", "bookings", "activities", "activity", "programs", "programming",
    "community", "info", "contact", "hello", "office", "frontdesk", "reception", "admin", "library",
    "manager", "music", "arts",
)
CONTACT_HINTS = ("contact", "about", "staff", "directory", "events", "booking", "connect", "visit", "team")
MAX_EXTRA_PAGES = 3
MAX_BYTES = 2_000_000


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


def extract_emails(html):
    """All plausible email addresses in a page (mailto links + visible text)."""
    soup = BeautifulSoup(html, "html.parser")
    found = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.lower().startswith("mailto:"):
            found.append(href[7:].split("?")[0])
    text = soup.get_text(" ")
    for pattern, replacement in OBFUSCATIONS:
        text = pattern.sub(replacement, text)
    found.extend(EMAIL_RE.findall(text))
    cleaned = []
    for email in found:
        email = email.strip().strip(".").lower()
        if not EMAIL_RE.fullmatch(email):
            continue
        local, _, domain = email.partition("@")
        if email.endswith(IGNORED_SUFFIXES) or domain in IGNORED_DOMAINS or local.startswith(IGNORED_PREFIXES):
            continue
        if email not in cleaned:
            cleaned.append(email)
    return cleaned


def contact_links(html, base_url):
    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base_url).netloc
    links = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"]).split("#")[0]
        if urlparse(url).netloc != host or url in links:
            continue
        label = (a.get_text(" ") + " " + a["href"]).lower()
        if any(h in label for h in CONTACT_HINTS):
            links.append(url)
    return links[:MAX_EXTRA_PAGES]


def rank_emails(emails, website):
    site = _registrable(urlparse(website or "").netloc)

    def score(email):
        local, _, domain = email.partition("@")
        s = 0
        if site and _registrable(domain) == site:
            s += 3
        if local.split(".")[0] in PREFERRED_PREFIXES or local in PREFERRED_PREFIXES:
            s += 2
        return -s

    return sorted(emails, key=score)


def find_emails(website, fetcher=None):
    url = _normalize_url(website)
    if not url:
        return []
    fetcher = fetcher or _Fetcher(f"AcappellaCRM/1.0 (+{current_app.config['OSM_CONTACT_EMAIL']})")
    page = fetcher.get(url)
    if page is None:
        return []
    html, final_url = page
    emails = extract_emails(html)
    for link in contact_links(html, final_url):
        extra = fetcher.get(link)
        if extra:
            for e in extract_emails(extra[0]):
                if e not in emails:
                    emails.append(e)
    return rank_emails(emails, final_url)


def enrich_lead(lead_id, user_id=None, fetcher=None):
    """Look for an email on the lead's website and save what's found."""
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    if lead is None:
        return None
    if not lead["website"]:
        if not lead["email"]:
            execute("UPDATE leads SET email_status = 'not_found' WHERE id = ?", (lead_id,))
            activity.log(lead_id, "email_not_found", "No website on file to look for an email", user_id=user_id)
        return []
    try:
        candidates = find_emails(lead["website"], fetcher=fetcher)
    except Exception:  # never let one bad site break a batch
        current_app.logger.exception("Email lookup failed for lead %s", lead_id)
        candidates = []
    if candidates:
        updates = {"email_candidates": json.dumps(candidates)}
        if not lead["email"]:
            updates.update(email=candidates[0], email_status="found")
        sets = ", ".join(f"{k} = ?" for k in updates)
        execute(f"UPDATE leads SET {sets} WHERE id = ?", (*updates.values(), lead_id))
        extra = f" (+{len(candidates) - 1} other option{'s' if len(candidates) > 2 else ''})" if len(candidates) > 1 else ""
        activity.log(lead_id, "email_found", f"Found {candidates[0]} on their website{extra}", user_id=user_id)
    elif not lead["email"]:
        execute("UPDATE leads SET email_status = 'not_found' WHERE id = ?", (lead_id,))
        activity.log(lead_id, "email_not_found", "No email on their website — may need a contact form or phone call", user_id=user_id)
    return candidates


def enrich_many(lead_ids, user_id=None):
    for lead_id in lead_ids:
        enrich_lead(lead_id, user_id=user_id)
