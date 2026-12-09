"""Campaigns (email sequences): enrolling leads and sending each step on time.

How a sequence runs:
- Enrolling a lead schedules step 1 for `delay_days` after enrollment
  (usually 0 = the next scheduler run inside the send window).
- Each time the scheduler runs, due steps are sent, up to the daily limit.
- A follow-up step with a blank subject is sent as a reply in the same email
  thread ("Re: ..."), which is how a normal "bump" looks.
- The sequence stops automatically when the lead replies, bounces, opts out,
  or a member moves the lead to a later pipeline stage.
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from flask import current_app

from . import activity
from .constants import ENROLLMENT_STOP_REASONS, HUMAN_STATUSES
from .db import execute, get_db, now_iso, query, scalar, utcnow
from .mailer import SendError, merge_context, render, send_to_lead
from .settings_store import get_settings, int_setting


def campaign_steps(campaign_id):
    return query("SELECT * FROM campaign_steps WHERE campaign_id = ? ORDER BY position", (campaign_id,))


def enroll_leads(lead_ids, campaign_id, user_id=None):
    """Enroll leads; returns {"enrolled": [...], "skipped": [(lead_name, reason), ...]}."""
    campaign = query("SELECT * FROM campaigns WHERE id = ?", (campaign_id,), one=True)
    steps = campaign_steps(campaign_id)
    if campaign is None or not steps:
        raise ValueError("That campaign has no emails yet.")
    first_delay = steps[0]["delay_days"]
    result = {"enrolled": [], "skipped": []}
    conn = get_db()
    batch = {}   # email -> venue name, for venues enrolled in this batch
    for lead_id in lead_ids:
        lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
        if lead is None:
            continue
        reason = None
        email = (lead["email"] or "").lower()
        twin = batch.get(email) or (email and query(
            "SELECT l.name FROM enrollments e JOIN leads l ON l.id = e.lead_id WHERE lower(l.email) = ? "
            "AND e.status = 'active' AND l.id != ? LIMIT 1", (email, lead_id), one=True))
        if lead["opted_out"]:
            reason = "opted out"
        elif not lead["email"]:
            reason = "no email yet"
        elif lead["email_status"] == "bounced":
            reason = "email bounced"
        elif lead["status"] in HUMAN_STATUSES:
            reason = f"already {lead['status'].replace('_', ' ')}"
        elif scalar("SELECT COUNT(*) FROM enrollments WHERE lead_id = ? AND status = 'active'", (lead_id,)):
            reason = "already in an active campaign"
        elif scalar("SELECT COUNT(*) FROM enrollments WHERE lead_id = ? AND campaign_id = ?", (lead_id, campaign_id)):
            reason = "already went through this campaign"
        elif twin:
            # Two venues sharing one inbox (campuses of one school): it gets these emails once.
            reason = f"same email as {twin if isinstance(twin, str) else twin['name']}, which is getting these emails"
        if reason:
            result["skipped"].append((lead["name"], reason))
            continue
        batch[email] = lead["name"]
        now = utcnow()
        conn.execute(
            "INSERT INTO enrollments (lead_id, campaign_id, next_send_at, enrolled_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (lead_id, campaign_id, (now + timedelta(days=first_delay)).isoformat(), user_id, now.isoformat(), now.isoformat()),
        )
        activity.log(lead_id, "enrolled", f"Enrolled in campaign “{campaign['name']}”", user_id=user_id, commit=False)
        result["enrolled"].append(lead_id)
    conn.commit()
    return result


def stop_enrollments(lead_id, reason, user_id=None, enrollment_id=None):
    """Stop active sequences for a lead (or one specific enrollment)."""
    sql = "SELECT e.id, c.name FROM enrollments e JOIN campaigns c ON c.id = e.campaign_id WHERE e.lead_id = ? AND e.status = 'active'"
    args = [lead_id]
    if enrollment_id:
        sql += " AND e.id = ?"
        args.append(enrollment_id)
    rows = query(sql, args)
    for row in rows:
        execute(
            "UPDATE enrollments SET status = 'stopped', stop_reason = ?, next_send_at = NULL, updated_at = ? WHERE id = ?",
            (reason, now_iso(), row["id"]),
        )
        why = ENROLLMENT_STOP_REASONS.get(reason, reason)
        activity.log(lead_id, "enrollment_stopped", f"Stopped campaign “{row['name']}” — {why}", user_id=user_id)
    return len(rows)


def _tz(settings):
    try:
        return ZoneInfo(settings.get("timezone") or "America/New_York")
    except Exception:
        return ZoneInfo("America/New_York")


def within_send_window(now, settings):
    local = now.astimezone(_tz(settings))
    if settings.get("send_weekdays_only") == "1" and local.weekday() >= 5:
        return False
    start, end = int_setting(settings, "send_window_start"), int_setting(settings, "send_window_end")
    return start <= local.hour < end


def sent_today(now, settings):
    local_midnight = datetime.combine(now.astimezone(_tz(settings)).date(), time(0), tzinfo=_tz(settings))
    return scalar(
        "SELECT COUNT(*) FROM messages WHERE direction = 'out' AND status IN ('sent', 'dry_run') AND created_at >= ?",
        (local_midnight.astimezone(ZoneInfo("UTC")).isoformat(),),
    )


def process_due(now=None, ignore_window=False):
    """Send every due sequence step (within limits). Returns a summary dict."""
    settings = get_settings()
    now = now or utcnow()
    if not ignore_window and not within_send_window(now, settings):
        return {"status": "skipped", "detail": "Outside the sending window"}
    remaining = int_setting(settings, "daily_send_limit") - sent_today(now, settings)
    batch = min(remaining, current_app.config["SENDS_PER_RUN"])
    if batch <= 0:
        return {"status": "skipped", "detail": "Daily send limit reached"}

    due = query(
        "SELECT e.*, l.status AS lead_status, l.opted_out, l.email, l.email_status, c.name AS campaign_name "
        "FROM enrollments e JOIN leads l ON l.id = e.lead_id JOIN campaigns c ON c.id = e.campaign_id "
        "WHERE e.status = 'active' AND c.active = 1 AND e.next_send_at <= ? ORDER BY e.next_send_at LIMIT ?",
        (now.isoformat(), batch),
    )
    sent = failed = stopped = 0
    for e in due:
        if e["opted_out"]:
            stopped += stop_enrollments(e["lead_id"], "opted_out", enrollment_id=e["id"])
            continue
        if e["lead_status"] in HUMAN_STATUSES:
            stopped += stop_enrollments(e["lead_id"], "status_changed", enrollment_id=e["id"])
            continue
        if not e["email"] or e["email_status"] == "bounced":
            stopped += stop_enrollments(e["lead_id"], "no_email" if not e["email"] else "bounced", enrollment_id=e["id"])
            continue
        steps = campaign_steps(e["campaign_id"])
        position = e["steps_sent"] + 1
        step = next((s for s in steps if s["position"] == position), None)
        if step is None:
            _complete(e)
            continue

        lead = query("SELECT * FROM leads WHERE id = ?", (e["lead_id"],), one=True)
        ctx = merge_context(lead, settings)
        body = render(step["body"], ctx)
        subject = render(step["subject"], ctx).strip()
        in_reply_to = references = None
        if position > 1 and e["thread_message_id"]:
            if not subject:
                base = e["thread_subject"] or ""
                subject = base if base.lower().startswith("re:") else f"Re: {base}"
                in_reply_to = e["thread_message_id"]
                last = query(
                    "SELECT message_id, references_header FROM messages WHERE enrollment_id = ? AND status != 'failed' "
                    "ORDER BY id DESC LIMIT 1",
                    (e["id"],),
                    one=True,
                )
                if last:
                    in_reply_to = last["message_id"]
                    references = last["references_header"] or e["thread_message_id"]
        if not subject:
            subject = f"Performance inquiry for {lead['name']}"

        try:
            msg = send_to_lead(e["lead_id"], subject, body, user_id=None, enrollment_id=e["id"],
                               step_position=position, in_reply_to=in_reply_to, references=references,
                               sent_at=now.isoformat())
        except SendError as exc:
            execute("UPDATE enrollments SET status = 'error', stop_reason = ?, updated_at = ? WHERE id = ?",
                    (str(exc), now_iso(), e["id"]))
            failed += 1
            continue
        if msg["status"] == "failed":
            # Leave it active and retry on the next run, but don't hammer: push 1 hour.
            execute("UPDATE enrollments SET next_send_at = ?, updated_at = ? WHERE id = ?",
                    ((now + timedelta(hours=1)).isoformat(), now_iso(), e["id"]))
            failed += 1
            continue

        sent += 1
        next_step = next((s for s in steps if s["position"] == position + 1), None)
        updates = {
            "steps_sent": position,
            "updated_at": now_iso(),
            "next_send_at": (now + timedelta(days=next_step["delay_days"])).isoformat() if next_step else None,
        }
        if position == 1 or not e["thread_message_id"]:
            updates["thread_message_id"] = msg["message_id"]
            updates["thread_subject"] = subject
        if next_step is None:
            updates["status"] = "completed"
        sets = ", ".join(f"{k} = ?" for k in updates)
        execute(f"UPDATE enrollments SET {sets} WHERE id = ?", (*updates.values(), e["id"]))
        if next_step is None:
            activity.log(e["lead_id"], "enrollment_completed",
                         f"Finished campaign “{e['campaign_name']}” with no reply yet", user_id=None)

    detail = f"Sent {sent}, failed {failed}, stopped {stopped}"
    return {"status": "ok" if not failed else "error", "detail": detail, "sent": sent, "failed": failed}


def _complete(enrollment):
    execute("UPDATE enrollments SET status = 'completed', next_send_at = NULL, updated_at = ? WHERE id = ?",
            (now_iso(), enrollment["id"]))
