"""App configuration, read from environment variables (or a .env file).

Every setting here can be overridden in `.env` — see `.env.example` for the
full list with explanations. Settings that group members should be able to
change from the web UI (group name, send window, daily limit, ...) live in the
database instead; see `crm/settings_store.py`.
"""
import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")
    DATABASE = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "instance", "crm.sqlite3"))
    # Public URL of the app — used to build unsubscribe links in emails.
    BASE_URL = os.environ.get("BASE_URL", "http://localhost:5050").rstrip("/")

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 30  # stay logged in for 30 days

    # --- Outgoing email (SMTP) -------------------------------------------
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = _int("SMTP_PORT", 587)
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_USE_SSL = _bool("SMTP_USE_SSL", False)  # True for port 465
    EMAIL_FROM_ADDRESS = os.environ.get("EMAIL_FROM_ADDRESS", "") or SMTP_USER

    # --- Incoming email (IMAP) — used to detect replies and bounces --------
    IMAP_HOST = os.environ.get("IMAP_HOST", "")
    IMAP_PORT = _int("IMAP_PORT", 993)
    IMAP_USER = os.environ.get("IMAP_USER", "") or SMTP_USER
    IMAP_PASSWORD = os.environ.get("IMAP_PASSWORD", "") or SMTP_PASSWORD
    IMAP_LOOKBACK_DAYS = _int("IMAP_LOOKBACK_DAYS", 7)

    # Dry run: emails are recorded in the CRM but never actually sent.
    # On by default until SMTP is configured, so nothing goes out by accident.
    EMAIL_DRY_RUN = _bool("EMAIL_DRY_RUN", default=not bool(SMTP_HOST))

    # --- Lead sourcing (free OpenStreetMap services) -----------------------
    NOMINATIM_URL = os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
    # Map servers, tried in order (comma-separated). The free public ones are often busy, so
    # a search falls back to the others and keeps retrying for a few minutes before giving up.
    OVERPASS_URL = os.environ.get("OVERPASS_URL", ",".join([
        "https://overpass-api.de/api/interpreter",
        "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ]))
    # OpenStreetMap asks for a contact address in the User-Agent of API users.
    # Left empty when none is configured: Nominatim rejects placeholder
    # addresses such as admin@example.org with 403 Forbidden.
    OSM_CONTACT_EMAIL = os.environ.get("OSM_CONTACT_EMAIL", "") or SMTP_USER or ""
    MAX_RESULTS_PER_CATEGORY = _int("MAX_RESULTS_PER_CATEGORY", 150)
    # Websites read at the same time when a search looks up emails (each one is a different venue's site).
    EMAIL_LOOKUP_WORKERS = _int("EMAIL_LOOKUP_WORKERS", 8)
    # When a site's normal pages show nobody useful, open them in a real (headless) browser too, for
    # staff directories built with JavaScript. Needs `playwright install chromium`; slower when on.
    RENDER_PAGES = _bool("RENDER_PAGES", True)
    # Web search for venues the map lists without a website (Brave Search API key; optional).
    BRAVE_SEARCH_API_KEY = os.environ.get("BRAVE_SEARCH_API_KEY", "")
    WEBSITE_SEARCH_LIMIT = _int("WEBSITE_SEARCH_LIMIT", 500)   # web searches per area search, at most
    MAX_RADIUS_MILES = _int("MAX_RADIUS_MILES", 100)

    # --- Background jobs ---------------------------------------------------
    SCHEDULER_ENABLED = _bool("SCHEDULER_ENABLED", True)
    SCHEDULER_INTERVAL_SECONDS = _int("SCHEDULER_INTERVAL_SECONDS", 300)
    # Max automated emails sent per scheduler run (spreads sends out over the day).
    SENDS_PER_RUN = _int("SENDS_PER_RUN", 10)
    # Tests set this so background work runs immediately in the request.
    RUN_JOBS_INLINE = False
    CSRF_DISABLED = False
