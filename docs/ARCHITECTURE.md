# How the CRM works (and how to change it)

## The big picture

```
 Browser ──► Flask routes (crm/routes/*.py) ──► SQLite database (crm/db.py)
                     │
                     ├─► sourcing.py ──► OpenStreetMap (Nominatim + Overpass)
                     ├─► websites.py ──► Wikidata, Brave Search API (websites the map lacks)
                     ├─► enrich.py   ──► venue websites (finding emails)
                     └─► mailer.py   ──► SMTP (sending)

 Scheduler thread (scheduler.py), every 5 minutes:
     jobs.run_all_jobs()
        1. inbox.poll_inbox()     IMAP → log replies/bounces, stop sequences
        2. outreach.process_due() send due campaign emails (window + daily limit)
```

Slow, one-off tasks (a map search, looking up emails on 50 websites) run in a small background thread pool via `jobs.submit(...)`, so pages stay fast.

## Data model

| Table | What it holds |
|---|---|
| `users` | Members: name, email, password hash, role (`admin`/`member`), active flag |
| `settings` | Key/value group settings edited on the Settings page |
| `searches` / `search_results` | Every map search and what it found (`lead_id` is set once a result becomes a lead). A search runs in two phases (`status`: `running` → `finding_emails` → `done`): the map query, then a website lookup per result (`lookup_status`, `email_candidates`; progress in `emails_checked`/`emails_total`), run in parallel by `sourcing.find_result_emails` with `EMAIL_LOOKUP_WORKERS` threads |
| `leads` | Venues (called "leads" in the code): contact info, pipeline `status`, `owner_id`, `email_status`, `opted_out`, reminder date, `email_candidates` (everyone with an email found on the site), `people` (the right person named without an email, with a likely address when the site's format is clear), `contact_form_url` |
| `tours` / `lead_tours` | Trips (name, dates, notes, `archived`) and which leads are on each (a lead can be on several); `lead_tours.stop_id` says which stop a venue is for |
| `tour_stops` | A tour's stops: `place`, dates, `radius_miles`, `categories`. Adding a stop runs a search (`searches.tour_id`/`stop_id`); when its map results are stored, `tours.add_search_venues` turns them into leads and puts them on the tour, before emails are looked up |
| `tour_exclusions` | Venues taken off a tour. Automatic adds (a stop's search, "search wider", "search again", new venue types on an edited stop) skip them; adding one by hand clears it |
| `gigs` | Booked performances: venue (`lead_id`), tour and stop, `gig_date`, `start_time`/`end_time`, notes. Adding one marks the venue booked; `gigs.ics_calendar` exports them |
| `campaigns` / `campaign_steps` | Email sequences; each step has `delay_days`, `subject` (blank = reply in thread), `body` |
| `enrollments` | A lead's progress through a campaign: `steps_sent`, `next_send_at`, `status`, `stop_reason` |
| `messages` | Every email in or out, with Message-ID headers used for threading and matching replies |
| `activities` | The timeline: every action by a member (`user_id`) or the system (`user_id` NULL) |
| `job_runs` | Log of scheduler runs, shown under Settings → Email connection & jobs |

**Rule of thumb:** whenever you change something about a lead, also call `activity.log(lead_id, kind, summary)` so it shows on the timeline.

## Common changes

### Add a new venue type to the map search
1. `crm/constants.py`: add a label to `LEAD_CATEGORIES`, e.g. `"museum": "Museums"`.
2. `crm/sourcing.py`: add OpenStreetMap tag filters to `SEARCH_FILTERS`, e.g. `"museum": [("tourism", "=", "museum")]`. Find tags at https://wiki.openstreetmap.org/wiki/Map_features.

### Change who the email finder looks for
Edit `crm/contact_roles.py`. For each venue type, `"best"` lists the job titles of the person most likely to book you (e.g. choir director at a school, life enrichment director at a senior community) and `"good"` lists related ones; `AVOID_ROLES` marks addresses described as something else (billing, HR, a district's Title IX coordinator…): they're kept as alternatives but never become a venue's email by themselves (`enrich.usable`). A new venue type gets its own entry keyed by its `LEAD_CATEGORIES` name. The finder (`crm/enrich.py`) reads the text around each email on the venue's site, so a personal address like `mlopez@school.org` ranks first when the page says "Maria Lopez · Choir Director"; it also saves that name and title on the lead. Scoring weights are the `SCORE_*` constants at the top of `enrich.py`. Re-run *Find emails on websites* on existing leads to apply changes: an address the finder picked earlier is swapped for a better-matched person only if nobody has emailed the lead yet, and typed-in or confirmed emails are never changed.

**Keeping contacts with the right venue.** After every search (and every single lookup or import), `enrich.flag_shared_contacts` looks for addresses found for more than one venue on different websites. Unless it's a general inbox (`PREFERRED_PREFIXES`) or the person's title or mailbox names the venue, the address is marked `elsewhere` on each venue ("Also found for …") and taken off as the main email, switching to the next usable address. Within one page, `page_contacts` drops staff entries whose `Building:`/`School:` field names another place, and on a school's pages inside a district site it ignores the district's footer. `find_site` returns nothing (with `moved_to`) when a venue's address now opens a different host that doesn't mention the venue. Tests: `tests/test_matching.py`.

### Websites the map doesn't have
`sourcing.fill_websites(search_id)` runs first in a search's email step, for results with no website: the venue's own Wikidata item (`wikidata` tag, property P856), then for libraries the operator's (`operator:wikidata`: the library system), then, if `BRAVE_SEARCH_API_KEY` is set, a web search (`websites.search_website`, at most one query a second). Search results are accepted only by `websites.site_is_venue`: not a directory/social site (`NOT_A_VENUE_SITE`), the page names the venue, and it mentions the street, phone, ZIP or (on the venue's own domain) the city. `website_source` on leads/search_results records where a website came from (`map`, `wikidata`, `library_system`, `web_search`, `manual`). `enrich.enrich_lead` also searches for a lead with no website.

### Change what counts as high-end
Edit `crm/venue_tiers.py`. Map evidence (name patterns, OpenStreetMap tags, district/town website addresses) is scored right after a search; website evidence (`SITE_RULES`: "tuition", "entrance fee", "Title I"…) is added when the email finder reads the venue's own pages (`find_site` returns `tier_signals`; `enrich.save_tier` merges them). Venue types listed in `CATEGORY_BASE` (libraries, places of worship) start with 1 point and need one more sign (public library by name or `PUBLIC_LIBRARY_SITE_RE`; a congregation's own website, music program or cathedral); name rules subtract for the exceptions. 2+ points = `tier = 'high'`, -2 or less = `'low'`; reasons are stored in `tier_reasons` and shown on the venue page. New stops and searches are high-end only unless the form says `venues=all` (`sourcing.wants_high_end`). A stop or search with `high_end = 1` auto-adds only high-end venues, and adds more as their websites qualify them (`sourcing._add_high_end`). After editing the rules, `flask rescore-tiers` re-scores stored leads and search results (`venue_tiers.rescore` keeps tag- and website-based reasons, since map tags aren't stored).

### How emails are scheduled
`outreach.enroll_leads` sets each first email for the next workday morning (`send_window_start`, default 9:00) in the venue's time zone (`venue_timezone`: state, else longitude), skipping weekends and US holidays; follow-ups use `follow_up_time`. Bulk starts go through `routes/outbox.confirm_page` (nothing is saved until confirmed) and create an `email_batches` row so the whole batch can be cancelled. `process_due` checks sending hours in the venue's time zone and does nothing while the `sending_paused` setting is "1".

### Change which places searches skip
Edit `crm/venue_rules.py`: each rule has a reason, the venue types it applies to, and name patterns and/or OpenStreetMap tags. Skipped places are still saved (`search_results.skip_reason`) and shown under "Review them" on the results page.

### Add a pipeline stage
Add it to `LEAD_STATUSES` in `crm/constants.py` (the order there is the order on the dashboard). If automated follow-ups should stop when a lead reaches it, add it to `HUMAN_STATUSES` too. The dashboard grid assumes 7 stages, so adjust `.pipeline` in `static/style.css` if you add more.

### Add a merge field for emails
Add it to `MERGE_FIELDS` and `merge_context()` in `crm/mailer.py`.

### Add a database column or table
Append a new migration to `MIGRATIONS` in `crm/db.py`, and never edit an old one:
```python
MIGRATIONS = [
    (1, MIGRATION_1),
    (2, "ALTER TABLE leads ADD COLUMN fee_quoted INTEGER;"),
]
```
It applies automatically the next time the app starts (or run `flask --app crm migrate`).

### Add a page
1. Add a route function to the matching file in `crm/routes/` (or create a new blueprint and register it in `crm/__init__.py`).
2. Protect it with `@login_required` (or `@admin_required`).
3. Create a template that starts with `{% extends "base.html" %}`. Every POST form needs `{{ csrf_field() }}`.
4. Add a link in the sidebar in `templates/base.html` if needed.

### Change sending behaviour
`crm/outreach.py` → `process_due()` holds all the rules (window, daily cap, when to stop). Per-run batch size is `SENDS_PER_RUN` in `.env`.

## Useful commands

```bash
flask --app crm run --debug     # run locally with auto-reload
flask --app crm run-jobs        # check inbox + send due emails once
flask --app crm create-admin    # make an admin from the terminal (e.g. if locked out)
flask --app crm migrate         # apply database migrations
pytest                          # run the tests
```

## Ideas for later

- Google Places as an optional second data source (better coverage, needs an API key and billing)
- Per-member sending (each person's own Gmail) instead of one group account
- Fees and set lists on gigs; a month-view calendar
- Email open/click tracking (often blocked by email apps, and it can hurt deliverability)
- A map of each tour's stops and venues
