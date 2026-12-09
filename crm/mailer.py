"""Composing and sending email from the group's account.

Templates use merge fields like {{name}} or {{first_name|there}} (the part
after | is the fallback when the field is empty). Every email gets a footer
with the group's mailing address and an unsubscribe link, as US law
(CAN-SPAM) requires for promotional email.
"""
import hashlib
import hmac
import json
import re
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from flask import current_app

from . import activity
from .constants import category_label
from .db import execute, get_db, now_iso, query
from .settings_store import get_settings

MERGE_RE = re.compile(r"\{\{\s*([a-zA-Z_]+)\s*(?:\|\s*([^}]*?))?\s*\}\}")
MERGE_FIELDS = {
    "name": "Venue / organization name",
    "first_name": "Contact's first name",
    "contact_name": "Contact's full name",
    "city": "City",
    "state": "State",
    "category": "Type of venue",
    "group_name": "Your group's name",
    "sender_name": "Name in the From line",
    "signature": "Email signature",
    "forward_to": "When writing to a general inbox and their website named the right person: "
                  "\"Could you pass this along to …?\" (blank otherwise)",
}


class SendError(Exception):
    pass


HONORIFICS = {"mr", "mrs", "ms", "miss", "mx", "dr", "rev", "fr", "sr", "br", "prof"}


def _first_name(contact):
    """"Maria Lopez" -> "Maria"; "Ms. Lopez" -> "Ms. Lopez" (so "Hi Ms. Lopez," reads right)."""
    words = contact.split()
    if not words:
        return ""
    if words[0].rstrip(".").lower() in HONORIFICS and len(words) > 1:
        return f"{words[0]} {words[-1]}"
    return words[0]


def merge_context(lead, settings=None):
    settings = settings or get_settings()
    sender = settings.get("sender_name") or settings.get("group_name")
    contact = (lead["contact_name"] or "").strip() if lead is not None else ""
    signature = settings.get("signature") or f"{sender}\n{settings.get('group_name')}"
    return {
        "name": lead["name"] if lead is not None else "",
        "first_name": _first_name(contact),
        "contact_name": contact,
        "city": (lead["city"] or "") if lead is not None else "",
        "state": (lead["state"] or "") if lead is not None else "",
        "category": category_label(lead["category"]) if lead is not None else "",
        "group_name": settings.get("group_name", ""),
        "sender_name": sender,
        "signature": signature,
        "forward_to": _forward_to(lead, contact),
    }


def _forward_to(lead, contact):
    """A polite line for general inboxes, naming the person their website lists for this (if we know)."""
    if lead is None or contact:
        return ""
    try:
        people = json.loads(lead["people"] or "[]")
    except (IndexError, KeyError, TypeError, ValueError):
        return ""
    if not people:
        return ""
    p = people[0]
    role = f", your {p['role'].lower()}" if p.get("role") else ""
    return f"Could you pass this along to {p['name']}{role}?"


def render(text, context):
    def replace(match):
        value = context.get(match.group(1).lower())
        return value if value else (match.group(2) or "")

    return MERGE_RE.sub(replace, text or "")


def unknown_fields(text):
    return sorted({m.group(1) for m in MERGE_RE.finditer(text or "") if m.group(1).lower() not in MERGE_FIELDS})


def unsubscribe_token(lead_id):
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, f"unsubscribe:{lead_id}".encode(), hashlib.sha256).hexdigest()[:32]


def unsubscribe_url(lead_id):
    return f"{current_app.config['BASE_URL']}/u/{lead_id}/{unsubscribe_token(lead_id)}"


def footer(lead_id, settings):
    lines = ["", "", "--"]
    if settings.get("mailing_address"):
        lines.append(f"{settings.get('group_name')} · {settings['mailing_address']}")
    lines.append(f"Prefer not to hear from us? {unsubscribe_url(lead_id)}")
    return "\n".join(lines)


def from_address():
    return current_app.config["EMAIL_FROM_ADDRESS"]


def _domain(address):
    return address.split("@")[-1] if address and "@" in address else "localhost"


def build_message(to_addr, subject, body, from_name, lead_id, in_reply_to=None, references=None):
    msg = EmailMessage()
    msg["From"] = formataddr((from_name, from_address() or "crm@localhost"))
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=_domain(from_address()))
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        refs = (references or "").split()
        if in_reply_to not in refs:
            refs.append(in_reply_to)
        msg["References"] = " ".join(refs)
    url = unsubscribe_url(lead_id)
    msg["List-Unsubscribe"] = f"<{url}>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(body)
    return msg


def smtp_send(msg):
    cfg = current_app.config
    if cfg["SMTP_USE_SSL"] or cfg["SMTP_PORT"] == 465:
        server = smtplib.SMTP_SSL(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=30)
    else:
        server = smtplib.SMTP(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=30)
        server.starttls()
    try:
        if cfg["SMTP_USER"]:
            server.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except smtplib.SMTPException:
            pass


def send_to_lead(lead_id, subject, body, *, user_id=None, enrollment_id=None, step_position=None,
                 in_reply_to=None, references=None, sent_at=None):
    """Send (or dry-run) one email to a lead and record it. Returns the message row."""
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    if lead is None:
        raise SendError("Lead not found.")
    if lead["opted_out"]:
        raise SendError(f"{lead['name']} has opted out of email.")
    if not lead["email"]:
        raise SendError(f"{lead['name']} has no email address yet.")
    if lead["email_status"] == "bounced":
        raise SendError(f"The email for {lead['name']} bounced — update it first.")
    if not subject.strip():
        raise SendError("The email needs a subject.")

    settings = get_settings()
    from_name = settings.get("sender_name") or settings.get("group_name")
    full_body = body.rstrip() + footer(lead_id, settings)
    msg = build_message(lead["email"], subject, full_body, from_name, lead_id, in_reply_to, references)

    status, error = "sent", None
    if current_app.config["EMAIL_DRY_RUN"]:
        status = "dry_run"
    else:
        try:
            smtp_send(msg)
        except Exception as exc:  # SMTP errors, timeouts, bad credentials...
            status, error = "failed", str(exc)[:500]

    now = sent_at or now_iso()
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO messages (lead_id, direction, status, subject, body, from_addr, to_addr, message_id, "
        "in_reply_to, references_header, enrollment_id, step_position, sent_by, error, created_at) "
        "VALUES (?, 'out', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (lead_id, status, subject, full_body, from_address(), lead["email"], msg["Message-ID"], in_reply_to,
         msg.get("References"), enrollment_id, step_position, user_id, error, now),
    )
    who = "Automated follow-up" if enrollment_id and step_position and step_position > 1 else (
        "Automated email" if enrollment_id else "Email")
    if status == "failed":
        activity.log(lead_id, "email_failed", f"{who} failed to send: {error}", user_id=user_id, commit=False)
    else:
        conn.execute("UPDATE leads SET last_contacted_at = ?, updated_at = ? WHERE id = ?", (now, now, lead_id))
        if lead["status"] == "new":
            conn.execute("UPDATE leads SET status = 'contacted' WHERE id = ?", (lead_id,))
            activity.log(lead_id, "status_changed", "Status: New → Contacted", user_id=user_id, commit=False)
        dry = " [dry run — not actually sent]" if status == "dry_run" else ""
        activity.log(lead_id, "email_sent", f"{who} sent: “{subject}”{dry}", user_id=user_id, commit=False)
    conn.commit()
    return query("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,), one=True)


def send_test_email(to_addr):
    """Settings page check that SMTP works."""
    settings = get_settings()
    msg = EmailMessage()
    msg["From"] = formataddr((settings.get("sender_name") or settings.get("group_name"), from_address()))
    msg["To"] = to_addr
    msg["Subject"] = "CRM test email"
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=_domain(from_address()))
    msg.set_content("If you're reading this, the CRM can send email from the group account.")
    smtp_send(msg)


def thread_for_reply(lead_id):
    """The most recent message with this lead, for replying in-thread."""
    return query(
        "SELECT * FROM messages WHERE lead_id = ? AND message_id IS NOT NULL AND status != 'failed' "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (lead_id,),
        one=True,
    )

