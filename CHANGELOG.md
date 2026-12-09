# Changelog

## Unreleased
- **Emails are scheduled, confirmed and cancellable.** Starting emails schedules the first one for the next workday morning in each venue's time zone (weekends and US holidays skipped); follow-ups also go out on workday mornings. Several venues at once: a confirmation page shows who gets what, a preview of the first email and the send times. New Emails → Scheduled page: cancel a whole batch or one venue, pause/resume all sending (a banner shows while paused). Reach out shows each venue's scheduled time
- **High-end filter.** Venues are labelled 💎 high-end or "tight budget" from their name, map tags, website address and their own pages (tuition, independent school, entrance-fee/life plan communities, upscale senior living brands vs. district websites, magnet and charter schools, Title I, nursing/rehab, affordable housing). Stops and area searches keep only high-end venues by default, with an “All venues” choice (more join once their websites qualify them); the Venues list, a tour's Venues tab and search results filter by it; hover the badge or open a venue for the reasons. Rules in `crm/venue_tiers.py`
- **Contacts must belong to their venue.** An address that turns up for several venues on different websites (a district official's address printed on every school's page, a district-wide staff list) is set aside, unless the person's title or the mailbox names the venue ("El Camino and El Primero Principal", galarza@) or it's one organization's general inbox (info@ shared by campuses). Typed-in, confirmed and already-emailed addresses are never touched. A venue's page warns when its email is the same as another venue's
- Legal-notice and HR-type contacts (Title IX, Section 504, superintendent, compliance, complaints…) are kept as alternatives but never picked as a venue's email; on a school's pages inside a district site, the district's footer doesn't count; staff entries that say they work at another building ("Building: Dahl Elementary") are dropped; website-platform help desks (School Loop, Finalsite, Edlio…) are ignored
- When a venue's website now opens another venue's site (a closed or merged school), nothing there is used and the venue's history says it may have closed
- A campaign never emails the same inbox twice for two venues that share it
- Searches survive busy map servers: several servers, retried for a few minutes. Search wider adds the next venues out even where the closest 150 per type were already found
- **Tour-centered workflow.** A tour page with four tabs that follow the work: Stops, Venues, Reach out, Schedule. Adding a stop (place, dates, radius, venue types) searches around it, and every venue found joins the tour by itself. **Search wider** re-searches a stop (or any search) further out and adds only new venues; venues you take off a tour stay off
- **Reach out** sorts a tour's venues: replies to answer, ready to email (start an email sequence in one click), call or use their form, no contact info, waiting for a reply
- **Gigs and schedule:** book a gig from the tour's Schedule tab, a venue's page or the call list (marks it booked); see everything under Gigs; export to any calendar (.ics)
- **Today** home page: replies to answer, call-backs and follow-ups due, upcoming gigs, each tour's progress and next step. Simpler navigation: Today, Tours, Venues, Call list, Gigs, Emails. Leads are now called venues
- Call list: "Interested" and "Booked a gig!" outcomes; asks for the right person by name when their website lists them
- Email finder finds more: decodes Cloudflare-protected addresses; finds pages through sitemaps and common addresses (/contact, /about) when a site's menu is built with JavaScript; reads deep contact pages, Shopify pages, and restaurant private-event, party and catering pages; retries old servers; tries www/non-www and the homepage when a venue's page has moved; branch libraries fall back to the system's general inbox; drops junk (error-tracker keys, placeholders, jobs@, hr@); prefers contact and event forms over job applications. On 120 real Hartford venue websites: emails 25 → 36 in the quick pass (41 with the browser pass), contact forms 15 → 22 (30)
- Picks up the venue's phone number from its website when the map has none (found for half the venues missing one)
- Names the right person when a site lists them without an email ("Chrissy Whalen, Vocal Music Teacher"), with a likely address when the site's email format is clear from other staff (shown as a guess, never used automatically)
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
