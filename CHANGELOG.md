# Changelog

## Unreleased
- Searches skip places you'd almost never gig at, for every venue type (home-care agencies, chain restaurants and cafés, driving schools and daycares, research libraries, funeral chapels, residential clubhouses, budget hotels…). Rules are editable in `crm/venue_rules.py`; skipped places stay reviewable on the results page and can still be added
- Call list: leads with no email, with who to ask for by venue type, click-to-call, contact-form links, and quick call logging (got the email, left a message, call back, not interested, wrong number)
- Stronger email finder: reads staff-list PDFs, follows school links to district staff directories (keeping only people listed with that school), notes each venue's contact form, and takes a closer look in a real browser (Playwright) at sites where nobody useful turned up. Searches show quick results first; the closer look fills in afterwards
- Searching finds emails in the same step: after the map search, each place's website is read (8 at a time) and results show the best email, the person's name and title, and anyone else found on the site. Progress shows on the results page; places can be added while it runs and get their emails when ready. New results filter: "With an email"
- Add leads to a tour by location: near a place (by distance, works even when the map has no city), from one search, or by city/state ("Connecticut" = "CT"). Preview before adding
- Leads list shows each lead's contact person and how many other contacts were found
- Map searches retry automatically when the free map service is briefly busy (429/502/503/504)
- Tours: group leads by trip, with dates, notes and per-tour progress (leads, contacted, replied, booked). Filter the Leads list by tour, add or remove leads in bulk or from a lead's page, and pick a tour when searching so added places join it. A lead can be on several tours; tours show in the CSV export
- Email finder looks for the right person, not just a general inbox: choir/music teachers at schools, life enrichment/activities directors at senior living, programming staff at libraries, and so on (editable in `crm/contact_roles.py`)
- Reads the name and job title next to each address and saves them as the lead's contact; the lead page shows them for every address found
- Reads staff directories and role pages first (up to 6 pages per site); skips admissions, alumni and single-event pages
- Re-running the finder upgrades an earlier auto-found inbox to a better-matched person if the lead hasn't been emailed yet
- `{{first_name}}` gives "Ms. Rivera" for contacts listed with a title, so greetings read "Hi Ms. Rivera,"
- Map searches no longer fail with 403 when no contact email is configured

## 1.0.0 — first version
- Team logins (admins and members); first-run setup
- Lead sourcing by radius from OpenStreetMap, 12 venue types, de-duplicated
- Email finder that reads venue websites (respects robots.txt)
- Pipeline with stages, owners, notes, follow-up reminders, full timeline
- Campaigns with merge fields and automatic in-thread follow-ups
- Sending through the group account (SMTP) with send window + daily cap; dry-run mode
- Reply, bounce and opt-out detection from the inbox (IMAP); sequences stop automatically
- Unsubscribe link + mailing address on every email (CAN-SPAM)
- Dashboard, team activity feed, CSV import/export, job log
