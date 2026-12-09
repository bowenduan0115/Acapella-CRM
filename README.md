# A Cappella Booking CRM

A web app for your group to **find venues near any tour stop, email them, follow up automatically, and track every conversation**: schools, libraries, retirement communities, restaurants, community centers and more.

- **Plan tours as stops.** Add each city on a trip, with dates and a radius. The app searches free OpenStreetMap data around it, skips places you'd never gig at, and puts the venues on the tour. Need more? Search wider, or search again at the same radius; adding venue types to a stop searches for them.
- **Find the right person's email.** Map data rarely includes email addresses, so the app reads each venue's own website (including staff directories) and looks for the person who'd book you: the choir or music teacher at a school, the life enrichment or activities director at a retirement community, the programming librarian at a library. Their name and title are saved on the lead. If no one like that is listed, it falls back to addresses like events@ or info@. It also picks up the venue's phone number and contact form, and names the right person even when their email is hidden, so the call list can say who to ask for. You can change who it looks for in `crm/contact_roles.py`.
- **Websites the map doesn't have.** Many places are on the map without a website. The app fills in what it can from Wikidata (a library branch gets its library system's site) and, with a free Brave Search API key in `.env` (`BRAVE_SEARCH_API_KEY`), searches the web for the rest. A found site is used only if its pages name the venue and its street, phone, ZIP code or city; the venue page marks it "found by web search". Without a key, a venue page's 🔍 button can't look one up, so add the website by hand.
- **Campaigns with automatic bumps.** A first email plus follow-ups (for example, after 5 and 12 days). Follow-ups arrive as replies in the same thread. Merge fields such as `{{name}}` and `{{first_name|there}}` personalize each email.
- **Reply detection.** The app checks the group inbox and attaches replies to the right lead. A reply, a bounce or an unsubscribe stops the sequence immediately.
- **A schedule.** Booked gigs with dates and times, per tour and overall, exportable to any calendar.
- **Everything is tracked.** Each venue has a pipeline stage (New → Contacted → Replied → In talks → Booked), an owner, notes, follow-up reminders, its full email thread and a timeline of every action. A team activity feed shows who did what.
- **Built for a team.** Members get their own logins; admins manage members and settings.
- **Scheduled, never sudden.** Emails are scheduled for the next workday morning in each venue's own time zone (weekends and holidays skipped). Before scheduling to several venues you see who gets what, a preview and the send times. Under Emails → Scheduled you can cancel a whole batch or one venue, or pause all sending.
- **High-end filter.** Venues get a 💎 high-end or "tight budget" label from their name, map data and website (tuition, entrance fees, district websites, Title I…); public libraries and places of worship with their own website or a music program count too. Stops and searches keep only high-end venues by default (choose “All venues” to include everything); lists filter by it. Rules are in `crm/venue_tiers.py`.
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

The whole job is three steps: **find venues, reach out (email or call), book gigs.** Everything for a trip lives on its tour page.

1. **Plan a tour.** Under **Tours → New tour**, name the trip. On its **Stops** tab, add each city with dates, a radius and the venue types you want. Each stop searches the map right away; every venue it finds joins the tour by itself (chains, closed places, home-care offices and the like are skipped), and the app reads each venue's website for the right person's email and phone number. **Search wider** re-searches a stop further out and adds only new venues; **Search again** does the same without widening, and editing a stop to add venue types searches for just those.
2. **Check the venues.** The **Venues** tab lists them by stop. Press ✕ to take one off the tour; it won't come back on a wider search (you can put it back at the bottom of the page).
3. **Reach out.** The **Reach out** tab sorts every venue by what to do next:
   - *They replied*: answer them from the venue's page, so the thread stays in the CRM.
   - *Ready to email*: pick an email sequence and press **Start emailing**. Follow-ups go out on their own until someone replies. Edit the wording under **Emails**.
   - *Call or use their website*: no email was found. Open the **Call list**, which says who to ask for (by name when their website lists the music teacher or activities director), lets you tap to call, and logs how it went: got their email, call back on a date, interested, or **booked on the spot**.
4. **Book.** When a venue says yes, add the gig (date and time) on the tour's **Schedule** tab, from the call list, or on the venue's page. It's marked booked, shows under **Gigs**, and **📅 Add to calendar** exports the schedule to Google Calendar, Apple Calendar or Outlook.
5. **Check Today.** The home page lists replies to answer, call-backs and follow-ups due, upcoming gigs, and each tour's progress with its next step.

You can also search any area without a tour (**Venues → Search an area**), add venues by hand, and import or export CSV files.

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
  tours.py           tours, stops, venues joining tours, gigs
  gigs.py            upcoming gigs and the calendar (.ics) export
  venue_rules.py     which places searches skip
  venue_tiers.py     which venues count as high-end (likely budget) or tight budget
  enrich.py          finding emails on venue websites
  websites.py        finding websites the map doesn't list (Wikidata, web search)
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
