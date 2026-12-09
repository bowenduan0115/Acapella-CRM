"""Read the group inbox (IMAP) to log replies and bounces against leads.

Matching, in order:
1. The reply's In-Reply-To / References headers point at an email we sent.
2. A bounce notice mentions the Message-ID of an email we sent.
3. The sender's address equals a lead's email.
Unmatched emails are ignored (the CRM never stores unrelated inbox mail).
Messages are read with BODY.PEEK, so nothing is marked as read in the inbox.
"""
import email
import imaplib
import re
from datetime import date, timedelta, timezone
from email import policy
from email.utils import getaddresses, parseaddr, parsedate_to_datetime

from bs4 import BeautifulSoup
from flask import current_app

from . import activity
from .db import get_db, now_iso, query
from .outreach import stop_enrollments

MSGID_RE = re.compile(r"<[^<>\s]+@[^<>\s]+>")
OPT_OUT_PHRASES = ("unsubscribe", "remove me", "stop emailing", "take me off", "do not contact", "don't contact")
BOUNCE_SENDERS = ("mailer-daemon", "postmaster")


def imap_configured():
    cfg = current_app.config
    return bool(cfg["IMAP_HOST"] and cfg["IMAP_USER"] and cfg["IMAP_PASSWORD"])


def _connect():
    cfg = current_app.config
    conn = imaplib.IMAP4_SSL(cfg["IMAP_HOST"], cfg["IMAP_PORT"], timeout=60)
    conn.login(cfg["IMAP_USER"], cfg["IMAP_PASSWORD"])
    return conn


def test_connection():
    conn = _connect()
    try:
        typ, _ = conn.select("INBOX", readonly=True)
        if typ != "OK":
            raise RuntimeError("Logged in, but couldn't open the inbox.")
    finally:
        conn.logout()


def poll_inbox(lookback_days=None):
    if not imap_configured():
        return {"status": "skipped", "detail": "Inbox not connected (IMAP settings missing)"}
    lookback_days = lookback_days or current_app.config["IMAP_LOOKBACK_DAYS"]
    since = (date.today() - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
    counts = {"matched": 0, "bounce": 0, "duplicate": 0, "unmatched": 0, "own": 0}
    conn = _connect()
    try:
        conn.select("INBOX", readonly=True)
        typ, data = conn.search(None, "SINCE", since)
        for num in (data[0].split() if typ == "OK" and data and data[0] else []):
            typ, parts = conn.fetch(num, "(BODY.PEEK[])")
            if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            outcome = handle_raw_message(parts[0][1])
            counts[outcome] = counts.get(outcome, 0) + 1
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    return {"status": "ok", "detail": f"{counts['matched']} new replies, {counts['bounce']} bounces"}


def _text_body(msg):
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        return part.get_content()
    part = msg.get_body(preferencelist=("html",))
    if part is not None:
        return BeautifulSoup(part.get_content(), "html.parser").get_text("\n")
    if not msg.is_multipart():
        try:
            return msg.get_content()
        except Exception:
            return ""
    # Bounce reports (multipart/report) etc.: join every text part.
    chunks = []
    for part in msg.walk():
        if part.get_content_maintype() == "text":
            try:
                chunks.append(part.get_content())
            except Exception:
                pass
    return "\n".join(chunks)


def _strip_quoted(text):
    """Drop the quoted original below a reply, for a cleaner conversation view."""
    lines = []
    for line in text.splitlines():
        if re.match(r"^\s*On .+ wrote:\s*$", line) or line.startswith("-----Original Message-----"):
            break
        if line.startswith(">"):
            continue
        lines.append(line)
    cleaned = "\n".join(lines).strip()
    return cleaned or text.strip()


def _message_date(msg):
    try:
        dt = parsedate_to_datetime(msg["Date"])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except Exception:
        return now_iso()


def handle_raw_message(raw):
    """Process one raw email. Returns 'matched', 'bounce', 'duplicate', 'unmatched' or 'own'."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    message_id = (msg.get("Message-ID") or "").strip() or None
    if message_id and query("SELECT 1 FROM messages WHERE message_id = ?", (message_id,), one=True):
        return "duplicate"
    from_addr = parseaddr(msg.get("From", ""))[1].lower()
    if from_addr and from_addr == (current_app.config["EMAIL_FROM_ADDRESS"] or "").lower():
        return "own"

    body = _text_body(msg)
    is_bounce = from_addr.split("@")[0] in BOUNCE_SENDERS or msg.get_content_type() == "multipart/report"

    ref_ids = MSGID_RE.findall(" ".join(filter(None, [msg.get("In-Reply-To"), msg.get("References")])))
    if is_bounce:
        ref_ids += MSGID_RE.findall(raw.decode("utf-8", errors="replace"))
    lead_id = None
    for ref in ref_ids:
        row = query("SELECT lead_id FROM messages WHERE message_id = ? AND direction = 'out'", (ref,), one=True)
        if row:
            lead_id = row["lead_id"]
            break
    if lead_id is None and not is_bounce and from_addr:
        row = query(
            "SELECT id FROM leads WHERE email = ? COLLATE NOCASE ORDER BY last_contacted_at DESC LIMIT 1",
            (from_addr,),
            one=True,
        )
        lead_id = row["id"] if row else None
    if lead_id is None:
        return "unmatched"

    conn = get_db()
    received_at = _message_date(msg)
    subject = str(msg.get("Subject", ""))
    conn.execute(
        "INSERT INTO messages (lead_id, direction, status, subject, body, from_addr, to_addr, message_id, "
        "in_reply_to, references_header, created_at) VALUES (?, 'in', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (lead_id, "bounce" if is_bounce else "received", subject, _strip_quoted(body)[:20000], from_addr,
         ", ".join(a for _, a in getaddresses([msg.get("To", "")])), message_id, msg.get("In-Reply-To"),
         msg.get("References"), received_at),
    )
    conn.commit()
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)

    if is_bounce:
        conn.execute("UPDATE leads SET email_status = 'bounced', updated_at = ? WHERE id = ?", (now_iso(), lead_id))
        conn.commit()
        activity.log(lead_id, "bounce", f"Email to {lead['email']} bounced — find a different address", user_id=None)
        stop_enrollments(lead_id, "bounced")
        return "bounce"

    now = now_iso()
    conn.execute("UPDATE leads SET last_reply_at = ?, updated_at = ? WHERE id = ?", (received_at, now, lead_id))
    conn.commit()
    activity.log(lead_id, "reply_received", f"Reply from {from_addr}: “{subject}”", user_id=None)
    stop_enrollments(lead_id, "replied")

    head = _strip_quoted(body)[:300].lower()
    if any(p in head for p in OPT_OUT_PHRASES):
        conn.execute("UPDATE leads SET opted_out = 1, status = 'do_not_contact' WHERE id = ?", (lead_id,))
        conn.commit()
        activity.log(lead_id, "opted_out", "Asked not to be contacted (detected in their reply)", user_id=None)
    elif lead["status"] in ("new", "contacted"):
        conn.execute("UPDATE leads SET status = 'replied' WHERE id = ?", (lead_id,))
        conn.commit()
        activity.log(lead_id, "status_changed", f"Status: {lead['status'].title()} → Replied", user_id=None)
    return "matched"
