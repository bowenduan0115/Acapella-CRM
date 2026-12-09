"""Booked performances: upcoming gigs and a calendar file (.ics) for phones and Google Calendar."""
from datetime import datetime, timedelta, timezone

from .db import query

DEFAULT_GIG_MINUTES = 45


def upcoming_gigs(today, limit=None, tour_id=None):
    sql = ("SELECT gg.*, l.name AS venue, l.address, l.city, l.state, l.contact_name, l.phone, l.email, "
           "t.name AS tour_name, s.place AS stop_place FROM gigs gg JOIN leads l ON l.id = gg.lead_id "
           "LEFT JOIN tours t ON t.id = gg.tour_id LEFT JOIN tour_stops s ON s.id = gg.stop_id WHERE gg.gig_date >= ?")
    args = [today]
    if tour_id:
        sql += " AND gg.tour_id = ?"
        args.append(tour_id)
    sql += " ORDER BY gg.gig_date, gg.start_time IS NULL, gg.start_time"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return query(sql, args)


def lead_gigs(lead_id):
    return query("SELECT gg.*, t.name AS tour_name FROM gigs gg LEFT JOIN tours t ON t.id = gg.tour_id "
                 "WHERE gg.lead_id = ? ORDER BY gg.gig_date DESC", (lead_id,))


def _escape(text):
    return (str(text or "").replace("\\", "\\\\").replace(";", "\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n"))


def _fold(line):
    """iCalendar lines are at most 75 bytes; longer ones continue on the next line after a space."""
    out, raw = [], line.encode("utf-8")
    while len(raw) > 75:
        cut = 75
        while (raw[cut] & 0xC0) == 0x80:  # don't split a multi-byte character
            cut -= 1
        out.append(raw[:cut].decode("utf-8"))
        raw = b" " + raw[cut:]
    out.append(raw.decode("utf-8"))
    return "\r\n".join(out)


def ics_calendar(gigs, name):
    """An .ics file with one event per gig. Times are local ("floating"), as entered."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Acappella CRM//Gigs//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{_escape(name)}"]
    for gig in gigs:
        day = gig["gig_date"].replace("-", "")
        lines += ["BEGIN:VEVENT", f"UID:gig-{gig['id']}@acappella-crm", f"DTSTAMP:{stamp}"]
        if gig["start_time"]:
            start = datetime.fromisoformat(f"{gig['gig_date']}T{gig['start_time']}")
            end = (datetime.fromisoformat(f"{gig['gig_date']}T{gig['end_time']}") if gig["end_time"]
                   else start + timedelta(minutes=DEFAULT_GIG_MINUTES))
            if end <= start:
                end = start + timedelta(minutes=DEFAULT_GIG_MINUTES)
            lines += [f"DTSTART:{start:%Y%m%dT%H%M%S}", f"DTEND:{end:%Y%m%dT%H%M%S}"]
        else:
            next_day = (datetime.fromisoformat(gig["gig_date"]) + timedelta(days=1)).strftime("%Y%m%d")
            lines += [f"DTSTART;VALUE=DATE:{day}", f"DTEND;VALUE=DATE:{next_day}"]
        place = ", ".join(p for p in (gig["address"], gig["city"], gig["state"]) if p)
        details = [f"Contact: {gig['contact_name']}" if gig["contact_name"] else "",
                   f"Phone: {gig['phone']}" if gig["phone"] else "",
                   f"Email: {gig['email']}" if gig["email"] else "", gig["notes"] or ""]
        lines += [f"SUMMARY:{_escape('Gig: ' + gig['venue'])}"]
        if place:
            lines.append(f"LOCATION:{_escape(place)}")
        if any(details):
            lines.append(f"DESCRIPTION:{_escape(chr(10).join(d for d in details if d))}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
