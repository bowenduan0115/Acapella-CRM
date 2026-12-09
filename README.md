# A Cappella Booking CRM

A web app for your group to **find venues near any tour stop, email them, follow up automatically, and track every conversation**: schools, libraries, retirement communities, restaurants, community centers and more.

- **Find leads by radius.** Type a city (or ZIP) and a radius and pick venue types. The app searches free OpenStreetMap data and lists every match by distance. You choose which ones to add.
- **Find the right person's email.** Map data rarely includes email addresses, so the app reads each venue's own website (including staff directories) and looks for the person who'd book you: the choir or music teacher at a school, the life enrichment or activities director at a retirement community, the programming librarian at a library. Their name and title are saved on the lead. If no one like that is listed, it falls back to addresses like events@ or info@. When nothing turns up, the lead is flagged so someone can call or use the venue's contact form. You can change who it looks for in `crm/contact_roles.py`.
- **Campaigns with automatic bumps.** A first email plus follow-ups (for example, after 5 and 12 days). Follow-ups arrive as replies in the same thread. Merge fields such as `{{name}}` and `{{first_name|there}}` personalize each email.
- **Reply detection.** The app checks the group inbox and attaches replies to the right lead. A reply, a bounce or an unsubscribe stops the sequence immediately.
- **Everything is tracked.** Each lead has a pipeline stage (New → Contacted → Replied → In talks → Booked), an owner, notes, follow-up reminders, its full email thread and a timeline of every action. A team activity feed shows who did what.
- **Built for a team.** Members get their own logins; admins manage members and settings.
- **Stays within email rules.** It enforces a sending window and a daily limit, and adds a mailing address and unsubscribe link to every email (as the US CAN-SPAM law requires). It never emails anyone who opted out.
- **Safe to try.** Dry-run mode records emails without sending them until you connect the group account.

---

## 1. Try it on your computer (5 minutes)

You need Python 3.10 or newer.

```bash
cd acappella-crm
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium        # optional: lets the email finder read staff directories built with JavaScript
cp .env.example .env               # Windows: copy .env.example .env
flask --app crm run --port 5050
```

Open http://localhost:5050. (Port 5050 avoids a clash with AirPlay, which uses port 5000 on Macs.) The first visit walks you through creating the admin account.

**Want to look around with fake data first?**

```bash
DATABASE_PATH=instance/demo.sqlite3 python scripts/demo_data.py
DATABASE_PATH=instance/demo.sqlite3 flask --app crm run --port 5050
# log in as demo@example.org / demo-password
```

## 2. Connect the group's email

Until this step, the app runs in **dry-run mode**: everything works and is logged, but no email actually leaves.

For a Gmail account:

1. Sign in to the group account and turn on **2-Step Verification** (Google Account → Security).
2. Create an **App password** (Google Account → Security → App passwords) and copy the 16-character code.
3. Put these values in `.env`:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=yourgroup@gmail.com
   SMTP_PASSWORD=abcd efgh ijkl mnop
   IMAP_HOST=imap.gmail.com
   EMAIL_DRY_RUN=0
   BASE_URL=https://the-address-where-the-app-lives
   ```
4. Restart the app. Then go to **Settings → Email connection & jobs** and use the two test buttons.

Other providers (Outlook, Zoho, a school-run account) work the same way with their own SMTP and IMAP server names. If the group account is a Google Workspace account run by your school, its admin may have turned off app passwords, so check that first.

**Sending limits:** a regular Gmail account can send roughly 500 emails a day. The app defaults to **75 a day, weekdays 9am–5pm**, sent a few at a time, so cold outreach doesn't get the account flagged. Change this under Settings.

## 3. Put it online for the whole group

Everyone needs to reach the same running copy, so host it somewhere that stays on. Any host that runs Python or Docker **and gives you a persistent disk** works (the database is a single SQLite file). Examples include Render, Railway, Fly.io, or a small VPS. Prices and free tiers change often, so check the host's current plans.

- **Start command:** `gunicorn --workers 1 --threads 8 --timeout 120 wsgi:app` (included in `Procfile` and `Dockerfile`)
- **Environment variables:** everything from your `.env`, plus `DATABASE_PATH` pointing at the persistent disk (for example `/data/crm.sqlite3`), plus `SESSION_COOKIE_SECURE=1` once the site uses https.
- **Use one worker process.** The built-in scheduler runs inside the app every 5 minutes, checking the inbox and then sending due emails. If your host puts the app to sleep when nobody visits, the scheduler sleeps too. In that case, set `SCHEDULER_ENABLED=0` and use the host's cron feature to run `flask --app crm run-jobs` every 10 minutes.
- **Back up** the database file now and then. It's your whole CRM.
- Set a real `SECRET_KEY` before inviting anyone, and **don't change it afterwards**: unsubscribe links in emails you've already sent depend on it.

## 4. Day-to-day use

1. **Create a tour** under **Tours** (e.g. "Spring 2027 — New England", with dates). Each tour shows how many of its leads have been contacted, replied and booked.
2. **Find leads.** Enter a tour stop and a radius, pick the tour and tick venue types. The search finds the places, then reads each one's website for emails (usually a few minutes; the page shows progress). Results show the best email and contact for each place, plus anyone else found on its site. Add the good matches: everything you add joins the tour, with its contacts. A venue can be on more than one tour; places already in the CRM can be ticked and added to another tour too.
   To put many existing leads on a tour at once, open the tour and use **📍 Add leads by location**: everything near a place (most reliable), everything from one search, or by city/state. You see the list before anything is added.
3. **Check the Leads list.** Filter by tour and by "Missing email" and fill gaps by hand (call them, or use their site's contact form and log a note).
4. **Start a campaign.** Tick leads, choose *Bulk action → Start a campaign*. Three starter campaigns are included; edit the wording under **Campaigns**.
5. **Watch the dashboard.** "Replies waiting on us" lists every lead that has answered. Open one and reply from the lead page so the whole thread stays in the CRM.
6. **Move leads along the pipeline** as you negotiate. Use **notes** for phone calls and pricing, and **follow-up reminders** for anything manual.

## 5. Changing and extending it

The code is plain Python (Flask) plus HTML templates, written to be easy to change. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) explains where everything lives and walks through common changes: a new venue type, a new pipeline stage, a new database column, a new page.

Run the tests after any change:

```bash
pytest
```

## Project layout

```
crm/
  __init__.py        app setup, template helpers
  config.py          settings read from .env
  db.py              database schema + migrations
  auth.py            users, passwords, permissions
  sourcing.py        OpenStreetMap search
  tours.py           grouping leads by tour
  enrich.py          finding emails on venue websites
  contact_roles.py   job titles the email finder looks for, per venue type
  mailer.py          composing/sending email, merge fields, unsubscribe
  outreach.py        campaigns: enrolling leads, sending steps on schedule
  inbox.py           reading replies/bounces from the inbox
  jobs.py            background jobs + CLI commands
  scheduler.py       runs jobs every few minutes
  routes/            one file per section of the site
  templates/         HTML pages
  static/            CSS + JS
tests/               automated tests
scripts/demo_data.py fake data for trying things out
```

## A note on the data

OpenStreetMap is free and community-maintained, so coverage is very good in some towns and patchy in others. If a venue you know about doesn't show up, add it with **＋ Add lead** or import a spreadsheet (**Leads → Import CSV**). Please use the public OpenStreetMap services gently. The app makes one request per search, which is well within their usage policies.
