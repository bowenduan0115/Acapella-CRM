"""SQLite database access and schema migrations.

The schema is defined as a list of numbered migrations. To change the
database (add a column, a table, an index) append a NEW migration to
`MIGRATIONS` — never edit an old one, because existing installs have already
applied it. Migrations run automatically when the app starts.
"""
import sqlite3
from datetime import datetime, timezone

import click
from flask import current_app, g

MIGRATION_1 = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    location_query TEXT NOT NULL,
    display_name TEXT,
    lat REAL,
    lon REAL,
    radius_miles REAL NOT NULL,
    categories TEXT NOT NULL,              -- JSON list of category keys
    status TEXT NOT NULL DEFAULT 'queued', -- queued, running, done, error
    error TEXT,
    result_count INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    status TEXT NOT NULL DEFAULT 'new',
    address TEXT,
    city TEXT,
    state TEXT,
    postcode TEXT,
    lat REAL,
    lon REAL,
    phone TEXT,
    website TEXT,
    email TEXT,
    email_status TEXT NOT NULL DEFAULT 'missing', -- missing, found, confirmed, not_found, bounced
    email_candidates TEXT,                        -- JSON list found on the website
    contact_name TEXT,
    contact_role TEXT,
    owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    source TEXT NOT NULL DEFAULT 'manual',        -- manual, osm, csv
    osm_key TEXT UNIQUE,                          -- e.g. "node/12345"
    search_id INTEGER REFERENCES searches(id) ON DELETE SET NULL,
    opted_out INTEGER NOT NULL DEFAULT 0,
    next_follow_up TEXT,                          -- YYYY-MM-DD reminder date
    last_contacted_at TEXT,
    last_reply_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_leads_status ON leads(status);
CREATE INDEX idx_leads_owner ON leads(owner_id);
CREATE INDEX idx_leads_email ON leads(email COLLATE NOCASE);

CREATE TABLE search_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    search_id INTEGER NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    osm_key TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    address TEXT,
    city TEXT,
    state TEXT,
    postcode TEXT,
    lat REAL,
    lon REAL,
    distance_miles REAL,
    phone TEXT,
    website TEXT,
    email TEXT,
    lead_id INTEGER REFERENCES leads(id) ON DELETE SET NULL
);
CREATE INDEX idx_search_results_search ON search_results(search_id);

CREATE TABLE campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT,
    category TEXT,                         -- suggested lead category (optional)
    active INTEGER NOT NULL DEFAULT 1,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE campaign_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,             -- 1 = first email, 2 = first follow-up, ...
    delay_days INTEGER NOT NULL DEFAULT 0, -- days to wait after the previous step
    subject TEXT NOT NULL DEFAULT '',      -- blank on a follow-up = reply in the same thread
    body TEXT NOT NULL,
    UNIQUE (campaign_id, position)
);

CREATE TABLE enrollments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    steps_sent INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active', -- active, completed, stopped, error
    stop_reason TEXT,
    next_send_at TEXT,
    thread_message_id TEXT,
    thread_subject TEXT,
    enrolled_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (lead_id, campaign_id)
);
CREATE INDEX idx_enrollments_due ON enrollments(status, next_send_at);

CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    direction TEXT NOT NULL CHECK (direction IN ('out', 'in')),
    status TEXT NOT NULL,                  -- sent, dry_run, failed, received, bounce
    subject TEXT,
    body TEXT,
    from_addr TEXT,
    to_addr TEXT,
    message_id TEXT,
    in_reply_to TEXT,
    references_header TEXT,
    enrollment_id INTEGER REFERENCES enrollments(id) ON DELETE SET NULL,
    step_position INTEGER,
    sent_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_messages_message_id ON messages(message_id) WHERE message_id IS NOT NULL;
CREATE INDEX idx_messages_lead ON messages(lead_id, created_at);

CREATE TABLE activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_activities_lead ON activities(lead_id, created_at);
CREATE INDEX idx_activities_created ON activities(created_at);

CREATE TABLE job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT NOT NULL,
    status TEXT NOT NULL,                  -- ok, error, skipped
    detail TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
"""

# Tours: group leads by trip. A lead can be on several tours (the same school on
# the spring and the fall tour); a map search can belong to one tour, and leads
# added from it join that tour.
MIGRATION_2 = """
CREATE TABLE tours (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    start_date TEXT,                       -- YYYY-MM-DD
    end_date TEXT,                         -- YYYY-MM-DD
    notes TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE lead_tours (
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    tour_id INTEGER NOT NULL REFERENCES tours(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL,
    PRIMARY KEY (lead_id, tour_id)
);
CREATE INDEX idx_lead_tours_tour ON lead_tours(tour_id);

ALTER TABLE searches ADD COLUMN tour_id INTEGER REFERENCES tours(id) ON DELETE SET NULL;
"""

# Searches look up emails for every place they find, so results show contacts
# before anything is added. Each result keeps what its website lookup found.
MIGRATION_3 = """
ALTER TABLE search_results ADD COLUMN lookup_status TEXT;   -- NULL = not looked up, pending, done
ALTER TABLE search_results ADD COLUMN email_candidates TEXT; -- JSON list, best first (same shape as leads)
ALTER TABLE searches ADD COLUMN emails_total INTEGER NOT NULL DEFAULT 0;
ALTER TABLE searches ADD COLUMN emails_checked INTEGER NOT NULL DEFAULT 0;
"""

# Searches skip places you'd almost never gig at (venue_rules.py) but keep them,
# with the reason, so they can be reviewed. Website lookups also note a venue's
# contact form, for the call list.
MIGRATION_4 = """
ALTER TABLE search_results ADD COLUMN skip_reason TEXT;      -- NULL = shown; otherwise why it was skipped
ALTER TABLE search_results ADD COLUMN contact_form_url TEXT;
ALTER TABLE leads ADD COLUMN contact_form_url TEXT;
"""

# Tours are planned as stops (a place, dates, how far around it to look). Adding a
# stop searches around it and its venues join the tour by themselves; venues taken
# off a tour are remembered so a wider search doesn't put them back. Booked
# performances are gigs, with a date and time, so a tour has a schedule.
MIGRATION_5 = """
CREATE TABLE tour_stops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tour_id INTEGER NOT NULL REFERENCES tours(id) ON DELETE CASCADE,
    place TEXT NOT NULL,                   -- what was typed, e.g. "Hartford, CT"
    start_date TEXT,                       -- YYYY-MM-DD
    end_date TEXT,
    radius_miles REAL NOT NULL DEFAULT 10,
    categories TEXT NOT NULL DEFAULT '[]', -- JSON list of venue types
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_tour_stops_tour ON tour_stops(tour_id);

ALTER TABLE searches ADD COLUMN stop_id INTEGER REFERENCES tour_stops(id) ON DELETE SET NULL;
ALTER TABLE lead_tours ADD COLUMN stop_id INTEGER REFERENCES tour_stops(id) ON DELETE SET NULL;

CREATE TABLE tour_exclusions (
    tour_id INTEGER NOT NULL REFERENCES tours(id) ON DELETE CASCADE,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    removed_at TEXT NOT NULL,
    PRIMARY KEY (tour_id, lead_id)
);

CREATE TABLE gigs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    tour_id INTEGER REFERENCES tours(id) ON DELETE SET NULL,
    stop_id INTEGER REFERENCES tour_stops(id) ON DELETE SET NULL,
    gig_date TEXT NOT NULL,                -- YYYY-MM-DD
    start_time TEXT,                       -- HH:MM
    end_time TEXT,
    notes TEXT,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_gigs_date ON gigs(gig_date);
CREATE INDEX idx_gigs_tour ON gigs(tour_id);
"""

# Some sites name the right person (e.g. "Chrissy Whalen, Vocal Music Teacher") without
# an email. Lookups keep them as people to ask for, for calls and general inboxes.
MIGRATION_6 = """
ALTER TABLE leads ADD COLUMN people TEXT;           -- JSON [{"name", "role", "likely_email"}]
ALTER TABLE search_results ADD COLUMN people TEXT;
"""

# Emails are scheduled in batches (one per "Start emailing"), so a batch can be cancelled
# at once. Venues get a budget tier ("high" = likely to have money for performers, "low" =
# unlikely) with the reasons, and searches/stops can keep only high-end venues.
MIGRATION_7 = """
CREATE TABLE email_batches (
    id INTEGER PRIMARY KEY,
    campaign_id INTEGER REFERENCES campaigns(id) ON DELETE SET NULL,
    tour_id INTEGER REFERENCES tours(id) ON DELETE SET NULL,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    cancelled_at TEXT
);
ALTER TABLE enrollments ADD COLUMN batch_id INTEGER REFERENCES email_batches(id) ON DELETE SET NULL;
ALTER TABLE leads ADD COLUMN tier TEXT;                -- 'high' | 'low' | NULL
ALTER TABLE leads ADD COLUMN tier_reasons TEXT;        -- JSON [{"label", "points", "source": "map"|"site"}]
ALTER TABLE search_results ADD COLUMN tier TEXT;
ALTER TABLE search_results ADD COLUMN tier_reasons TEXT;
ALTER TABLE searches ADD COLUMN high_end INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tour_stops ADD COLUMN high_end INTEGER NOT NULL DEFAULT 0;
"""

MIGRATION_8 = """
ALTER TABLE search_results ADD COLUMN wikidata TEXT;           -- the map's wikidata / operator:wikidata IDs
ALTER TABLE search_results ADD COLUMN operator_wikidata TEXT;
ALTER TABLE search_results ADD COLUMN website_source TEXT;     -- 'map' | 'wikidata' | 'library_system' | 'web_search'
ALTER TABLE leads ADD COLUMN website_source TEXT;
"""

MIGRATION_9 = """
-- Every web search for a place's website, so a place is never searched twice (searches cost credits).
CREATE TABLE website_searches (
    osm_key TEXT PRIMARY KEY,
    searched_at TEXT NOT NULL,
    website TEXT                   -- what was found, or NULL
);
"""

# Append new migrations here: (version_number, sql). Never edit old ones.
MIGRATIONS = [
    (1, MIGRATION_1),
    (2, MIGRATION_2),
    (3, MIGRATION_3),
    (4, MIGRATION_4),
    (5, MIGRATION_5),
    (6, MIGRATION_6),
    (7, MIGRATION_7),
    (8, MIGRATION_8),
    (9, MIGRATION_9),
]


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def now_iso():
    return utcnow().isoformat()


def connect(path):
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def query(sql, args=(), one=False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    cur.close()
    return (rows[0] if rows else None) if one else rows


def scalar(sql, args=()):
    row = get_db().execute(sql, args).fetchone()
    return row[0] if row else None


def execute(sql, args=(), commit=True):
    conn = get_db()
    cur = conn.execute(sql, args)
    if commit:
        conn.commit()
    return cur.lastrowid


def migrate(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    current = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]
    applied = []
    for version, sql in MIGRATIONS:
        if version > current:
            conn.executescript(sql)
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            conn.commit()
            applied.append(version)
    return applied


def init_app(app):
    import os

    db_dir = os.path.dirname(app.config["DATABASE"])
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = connect(app.config["DATABASE"])
    try:
        migrate(conn)
    finally:
        conn.close()
    app.teardown_appcontext(close_db)

    @app.cli.command("migrate")
    def migrate_command():
        """Apply any pending database migrations."""
        conn = connect(app.config["DATABASE"])
        try:
            applied = migrate(conn)
        finally:
            conn.close()
        click.echo(f"Applied migrations: {applied or 'none (up to date)'}")
