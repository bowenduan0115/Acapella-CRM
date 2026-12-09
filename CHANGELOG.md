# Changelog

## Unreleased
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
