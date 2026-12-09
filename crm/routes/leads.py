"""The pipeline: lead list, lead detail (conversation + timeline), editing,
emailing, notes, bulk actions, CSV import/export."""
import csv
import io
import json
from urllib.parse import parse_qsl

from flask import (Blueprint, Response, abort, flash, g, jsonify, redirect, render_template, request,
                   url_for)
from werkzeug.datastructures import MultiDict

from .. import activity
from ..auth import active_users, is_admin, login_required
from ..constants import HUMAN_STATUSES, LEAD_CATEGORIES, LEAD_STATUSES, category_label, status_label
from ..db import execute, get_db, now_iso, query, scalar
from ..enrich import enrich_lead, enrich_many, stored_candidates
from ..gigs import lead_gigs
from ..jobs import submit
from ..mailer import MERGE_FIELDS, SendError, merge_context, render, send_to_lead, thread_for_reply
from ..outreach import enroll_leads, stop_enrollments
from ..settings_store import local_today
from ..tours import add_leads, all_tours, get_tour, parse_tour_id, remove_leads, tours_by_lead

bp = Blueprint("leads", __name__, url_prefix="/leads")

EDITABLE_FIELDS = {
    "name": "Name", "category": "Category", "contact_name": "Contact name", "contact_role": "Contact role",
    "email": "Email", "phone": "Phone", "website": "Website", "address": "Address", "city": "City",
    "state": "State", "postcode": "ZIP", "owner_id": "Owner", "next_follow_up": "Follow-up date",
}
SORTS = {
    "updated": "l.updated_at DESC",
    "name": "l.name COLLATE NOCASE ASC",
    "created": "l.created_at DESC",
    "contacted": "l.last_contacted_at IS NULL, l.last_contacted_at DESC",
    "follow_up": "l.next_follow_up IS NULL, l.next_follow_up ASC",
}
CSV_COLUMNS = ["name", "category", "status", "contact_name", "contact_role", "email", "phone", "website",
               "address", "city", "state", "postcode"]


def _get_lead(lead_id):
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    if lead is None:
        abort(404)
    return lead


def _filters(args):
    where, params = ["1=1"], []
    q = (args.get("q") or "").strip()
    if q:
        where.append("(l.name LIKE ? OR l.city LIKE ? OR l.email LIKE ? OR l.contact_name LIKE ?)")
        params += [f"%{q}%"] * 4
    if args.get("status"):
        where.append("l.status = ?")
        params.append(args["status"])
    if args.get("tier") in ("high", "low"):
        where.append("l.tier = ?")
        params.append(args["tier"])
    if args.get("category"):
        where.append("l.category = ?")
        params.append(args["category"])
    if args.get("state"):
        where.append("UPPER(l.state) = UPPER(?)")
        params.append(args["state"].strip())
    owner = args.get("owner")
    if owner == "me":
        where.append("l.owner_id = ?")
        params.append(g.user["id"])
    elif owner == "none":
        where.append("l.owner_id IS NULL")
    elif owner and owner.isdigit():
        where.append("l.owner_id = ?")
        params.append(int(owner))
    email = args.get("email")
    if email == "has":
        where.append("l.email IS NOT NULL AND l.email != '' AND l.email_status != 'bounced'")
    elif email == "missing":
        where.append("(l.email IS NULL OR l.email = '')")
    elif email == "bounced":
        where.append("l.email_status = 'bounced'")
    tour = args.get("tour") or ""
    if tour == "none":
        where.append("NOT EXISTS (SELECT 1 FROM lead_tours lt WHERE lt.lead_id = l.id)")
    elif tour.isdigit():
        where.append("EXISTS (SELECT 1 FROM lead_tours lt WHERE lt.lead_id = l.id AND lt.tour_id = ?)")
        params.append(int(tour))
    if args.get("search_id", "").isdigit():
        where.append("l.search_id = ?")
        params.append(int(args["search_id"]))
    if args.get("due") == "1":
        where.append("l.next_follow_up IS NOT NULL AND l.next_follow_up <= ?")
        params.append(local_today())
    return " AND ".join(where), params


@bp.route("/")
@login_required
def index():
    where, params = _filters(request.args)
    sort = SORTS.get(request.args.get("sort"), SORTS["updated"])
    per_page = min(200, max(10, request.args.get("per_page", 50, type=int)))
    page = max(1, request.args.get("page", 1, type=int))
    total = scalar(f"SELECT COUNT(*) FROM leads l WHERE {where}", params)
    rows = query(
        f"SELECT l.*, u.name AS owner_name, "
        f"(SELECT c.name FROM enrollments e JOIN campaigns c ON c.id = e.campaign_id "
        f" WHERE e.lead_id = l.id AND e.status = 'active' LIMIT 1) AS active_campaign "
        f"FROM leads l LEFT JOIN users u ON u.id = l.owner_id WHERE {where} ORDER BY {sort} LIMIT ? OFFSET ?",
        (*params, per_page, (page - 1) * per_page),
    )
    campaigns = query("SELECT id, name FROM campaigns WHERE active = 1 ORDER BY name")
    args = request.args.to_dict()
    args.pop("page", None)
    current_tour = get_tour(int(args["tour"])) if args.get("tour", "").isdigit() else None
    return render_template(
        "leads/list.html", leads=rows, total=total, page=page, per_page=per_page,
        pages=max(1, -(-total // per_page)), users=active_users(), campaigns=campaigns, args=args,
        tours=all_tours(include_archived=True), current_tour=current_tour,
        lead_tours=tours_by_lead([r["id"] for r in rows]),
    )


@bp.route("/export.csv")
@login_required
def export_csv():
    where, params = _filters(request.args)
    rows = query(
        f"SELECT l.*, u.name AS owner_name FROM leads l LEFT JOIN users u ON u.id = l.owner_id WHERE {where} ORDER BY l.name",
        params,
    )
    out = io.StringIO()
    writer = csv.writer(out)
    header = CSV_COLUMNS + ["tours", "owner", "opted_out", "last_contacted_at", "last_reply_at", "next_follow_up", "crm_id"]
    writer.writerow(header)
    tours = tours_by_lead([r["id"] for r in rows])
    for r in rows:
        writer.writerow([r[c] or "" for c in CSV_COLUMNS] + [
            "; ".join(t["name"] for t in tours.get(r["id"], [])),
            r["owner_name"] or "", "yes" if r["opted_out"] else "", r["last_contacted_at"] or "",
            r["last_reply_at"] or "", r["next_follow_up"] or "", r["id"],
        ])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=leads.csv"})


@bp.route("/import", methods=["GET", "POST"])
@login_required
def import_csv():
    if request.method == "POST":
        file = request.files.get("file")
        if not file or not file.filename:
            flash("Choose a CSV file to upload.", "error")
            return redirect(url_for("leads.import_csv"))
        text = file.read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        fields = {(f or "").strip().lower(): f for f in (reader.fieldnames or [])}
        if "name" not in fields:
            flash("The CSV needs at least a 'name' column.", "error")
            return redirect(url_for("leads.import_csv"))
        created = skipped = 0
        conn = get_db()
        for row in reader:
            data = {c: (row.get(fields[c]) or "").strip() for c in CSV_COLUMNS if c in fields}
            if not data.get("name"):
                skipped += 1
                continue
            if data.get("email") and conn.execute("SELECT 1 FROM leads WHERE email = ? COLLATE NOCASE", (data["email"],)).fetchone():
                skipped += 1
                continue
            category = data.get("category", "").lower().replace(" ", "_")
            data["category"] = category if category in LEAD_CATEGORIES else "other"
            data["status"] = data.get("status") if data.get("status") in LEAD_STATUSES else "new"
            data["email"] = data.get("email", "").lower() or None
            now = now_iso()
            cols = list(data) + ["email_status", "source", "owner_id", "created_at", "updated_at"]
            vals = list(data.values()) + ["confirmed" if data["email"] else "missing", "csv", g.user["id"], now, now]
            cur = conn.execute(f"INSERT INTO leads ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
            activity.log(cur.lastrowid, "created", f"Imported from {file.filename}", commit=False)
            created += 1
        conn.commit()
        flash(f"Imported {created} lead{'s' if created != 1 else ''}" + (f", skipped {skipped} (blank or duplicate email)" if skipped else "") + ".", "success")
        return redirect(url_for("leads.index", sort="created"))
    return render_template("leads/import.html", columns=CSV_COLUMNS, categories=LEAD_CATEGORIES)


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        form = request.form
        if not form.get("name", "").strip():
            flash("A lead needs a name.", "error")
            return render_template("leads/form.html", lead=form, users=active_users(), tours=all_tours())
        now = now_iso()
        email = form.get("email", "").strip().lower() or None
        lead_id = execute(
            "INSERT INTO leads (name, category, contact_name, contact_role, email, email_status, phone, website, "
            "address, city, state, postcode, owner_id, next_follow_up, source, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'manual', ?, ?)",
            (form["name"].strip(), form.get("category") or "other", form.get("contact_name") or None,
             form.get("contact_role") or None, email, "confirmed" if email else "missing", form.get("phone") or None,
             form.get("website") or None, form.get("address") or None, form.get("city") or None,
             form.get("state") or None, form.get("postcode") or None,
             int(form["owner_id"]) if form.get("owner_id", "").isdigit() else None,
             form.get("next_follow_up") or None, now, now),
        )
        activity.log(lead_id, "created", "Added by hand")
        if form.get("note", "").strip():
            activity.log(lead_id, "note", form["note"].strip())
        tour_id = parse_tour_id(form.get("tour_id"))
        if tour_id:
            add_leads([lead_id], tour_id)
        return redirect(url_for("leads.detail", lead_id=lead_id))
    return render_template("leads/form.html", lead={"owner_id": g.user["id"], "tour_id": request.args.get("tour", "")},
                           users=active_users(), tours=all_tours())


@bp.route("/<int:lead_id>")
@login_required
def detail(lead_id):
    lead = _get_lead(lead_id)
    owner = query("SELECT name FROM users WHERE id = ?", (lead["owner_id"],), one=True) if lead["owner_id"] else None
    messages = query(
        "SELECT m.*, u.name AS sender_name FROM messages m LEFT JOIN users u ON u.id = m.sent_by "
        "WHERE m.lead_id = ? ORDER BY m.created_at, m.id", (lead_id,))
    timeline = query(
        "SELECT a.*, u.name AS user_name FROM activities a LEFT JOIN users u ON u.id = a.user_id "
        "WHERE a.lead_id = ? ORDER BY a.created_at DESC, a.id DESC", (lead_id,))
    enrollments = query(
        "SELECT e.*, c.name AS campaign_name, (SELECT COUNT(*) FROM campaign_steps s WHERE s.campaign_id = c.id) AS total_steps "
        "FROM enrollments e JOIN campaigns c ON c.id = e.campaign_id WHERE e.lead_id = ? ORDER BY e.created_at DESC",
        (lead_id,))
    campaigns = query("SELECT id, name FROM campaigns WHERE active = 1 ORDER BY name")
    templates = query(
        "SELECT s.id, s.position, c.name AS campaign_name FROM campaign_steps s JOIN campaigns c ON c.id = s.campaign_id "
        "ORDER BY c.name, s.position")
    last = thread_for_reply(lead_id)
    reply_subject = ""
    if last is not None and last["subject"]:
        reply_subject = last["subject"] if last["subject"].lower().startswith("re:") else f"Re: {last['subject']}"
    return render_template(
        "leads/detail.html", lead=lead, owner=owner, messages=messages, timeline=timeline, enrollments=enrollments,
        campaigns=campaigns, templates=templates, users=active_users(), last_message=last,
        reply_subject=reply_subject, merge_fields=MERGE_FIELDS,
        candidates=stored_candidates(lead),
        same_email=query("SELECT id, name FROM leads WHERE lower(email) = lower(?) AND id != ? ORDER BY name",
                         (lead["email"], lead_id)) if lead["email"] else [],
        lead_tour_list=tours_by_lead([lead_id]).get(lead_id, []), tours=all_tours(),
        gigs=lead_gigs(lead_id), today=local_today(), call_outcomes=_call_outcomes(),
    )


def _call_outcomes():
    from .calls import OUTCOMES

    return OUTCOMES


@bp.route("/<int:lead_id>/edit", methods=["GET", "POST"])
@login_required
def edit(lead_id):
    lead = _get_lead(lead_id)
    if request.method == "GET":
        return render_template("leads/form.html", lead=lead, users=active_users())
    form = request.form
    if not form.get("name", "").strip():
        flash("A lead needs a name.", "error")
        return redirect(url_for("leads.edit", lead_id=lead_id))
    changes, updates = [], {}
    for field, label in EDITABLE_FIELDS.items():
        if field not in form:
            continue
        raw = form.get(field, "").strip()
        value = (int(raw) if raw.isdigit() else None) if field == "owner_id" else (raw or None)
        if field == "email" and value:
            value = value.lower()
        if field == "name":
            value = raw
        if value != lead[field]:
            updates[field] = value
            if field == "owner_id":
                new_owner = query("SELECT name FROM users WHERE id = ?", (value,), one=True) if value else None
                activity.log(lead_id, "owner_changed", f"Owner → {new_owner['name'] if new_owner else 'nobody'}", commit=False)
            elif field == "category":
                changes.append(f"{label}: {category_label(value)}")
            else:
                changes.append(f"{label}: {value or '(cleared)'}")
    if "email" in updates:
        updates["email_status"] = "confirmed" if updates["email"] else "missing"
    if "website" in updates:
        updates["website_source"] = "manual" if updates["website"] else None
    if updates:
        updates["updated_at"] = now_iso()
        sets = ", ".join(f"{k} = ?" for k in updates)
        get_db().execute(f"UPDATE leads SET {sets} WHERE id = ?", (*updates.values(), lead_id))
        if changes:
            activity.log(lead_id, "updated", "Updated " + "; ".join(changes), commit=False)
        get_db().commit()
        flash("Saved.", "success")
    return redirect(url_for("leads.detail", lead_id=lead_id))


def change_status(lead, new_status):
    if new_status not in LEAD_STATUSES or new_status == lead["status"]:
        return False
    updates = "status = ?, updated_at = ?"
    args = [new_status, now_iso()]
    if new_status == "do_not_contact":
        updates += ", opted_out = 1"
    execute(f"UPDATE leads SET {updates} WHERE id = ?", (*args, lead["id"]))
    activity.log(lead["id"], "status_changed", f"Status: {status_label(lead['status'])} → {status_label(new_status)}")
    if new_status in HUMAN_STATUSES:
        stop_enrollments(lead["id"], "opted_out" if new_status == "do_not_contact" else "status_changed",
                         user_id=g.user["id"])
    return True


@bp.route("/<int:lead_id>/status", methods=["POST"])
@login_required
def set_status(lead_id):
    new_status = request.form.get("status")
    if change_status(_get_lead(lead_id), new_status) and new_status == "booked" and not lead_gigs(lead_id):
        flash("Marked booked. Add the date under “Gigs” so it's on the schedule.", "success")
        return redirect(url_for("leads.detail", lead_id=lead_id) + "#gigs")
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/claim", methods=["POST"])
@login_required
def claim(lead_id):
    _get_lead(lead_id)
    execute("UPDATE leads SET owner_id = ?, updated_at = ? WHERE id = ?", (g.user["id"], now_iso(), lead_id))
    activity.log(lead_id, "owner_changed", f"Owner → {g.user['name']}")
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/follow-up", methods=["POST"])
@login_required
def set_follow_up(lead_id):
    lead = _get_lead(lead_id)
    value = request.form.get("next_follow_up") or None
    if value != lead["next_follow_up"]:
        execute("UPDATE leads SET next_follow_up = ?, updated_at = ? WHERE id = ?", (value, now_iso(), lead_id))
        activity.log(lead_id, "updated", f"Follow-up reminder: {value}" if value else "Cleared follow-up reminder")
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/note", methods=["POST"])
@login_required
def add_note(lead_id):
    _get_lead(lead_id)
    text = request.form.get("note", "").strip()
    if text:
        activity.log(lead_id, "note", text)
        execute("UPDATE leads SET updated_at = ? WHERE id = ?", (now_iso(), lead_id))
    return redirect(url_for("leads.detail", lead_id=lead_id) + "#timeline")


@bp.route("/<int:lead_id>/template/<int:step_id>")
@login_required
def render_template_step(lead_id, step_id):
    lead = _get_lead(lead_id)
    step = query("SELECT * FROM campaign_steps WHERE id = ?", (step_id,), one=True)
    if step is None:
        abort(404)
    ctx = merge_context(lead)
    return jsonify(subject=render(step["subject"], ctx), body=render(step["body"], ctx))


@bp.route("/<int:lead_id>/email", methods=["POST"])
@login_required
def send_email(lead_id):
    lead = _get_lead(lead_id)
    subject = request.form.get("subject", "").strip()
    body = render(request.form.get("body", ""), merge_context(lead))
    in_reply_to = references = None
    if request.form.get("in_reply_to"):
        parent = query("SELECT * FROM messages WHERE lead_id = ? AND message_id = ?",
                       (lead_id, request.form["in_reply_to"]), one=True)
        if parent:
            in_reply_to = parent["message_id"]
            references = parent["references_header"]
    try:
        msg = send_to_lead(lead_id, render(subject, merge_context(lead)), body, user_id=g.user["id"],
                           in_reply_to=in_reply_to, references=references)
    except SendError as exc:
        flash(str(exc), "error")
        return redirect(url_for("leads.detail", lead_id=lead_id) + "#compose")
    if msg["status"] == "failed":
        flash(f"Email failed to send: {msg['error']}", "error")
    else:
        if request.form.get("stop_sequence"):
            stop_enrollments(lead_id, "manual", user_id=g.user["id"])
        flash("Email recorded (dry run, not actually sent)." if msg["status"] == "dry_run" else "Email sent.", "success")
    return redirect(url_for("leads.detail", lead_id=lead_id) + "#conversation")


@bp.route("/<int:lead_id>/enroll", methods=["POST"])
@login_required
def enroll(lead_id):
    _get_lead(lead_id)
    try:
        result = enroll_leads([lead_id], request.form.get("campaign_id", type=int), user_id=g.user["id"])
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("leads.detail", lead_id=lead_id))
    if result["enrolled"]:
        from ..outreach import fmt_when, venue_timezone
        from ..settings_store import get_settings
        when = fmt_when(result["first_send"][lead_id], venue_timezone(_get_lead(lead_id), get_settings()))
        flash(f"Scheduled: the first email goes out {when}. Cancel it under Emails → Scheduled if anything's wrong.", "success")
    else:
        flash(f"Not enrolled: {result['skipped'][0][1]}.", "error")
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/enrollments/<int:enrollment_id>/stop", methods=["POST"])
@login_required
def stop_enrollment(lead_id, enrollment_id):
    stop_enrollments(lead_id, "manual", user_id=g.user["id"], enrollment_id=enrollment_id)
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/find-email", methods=["POST"])
@login_required
def find_email(lead_id):
    _get_lead(lead_id)
    found = enrich_lead(lead_id, user_id=g.user["id"])
    lead = query("SELECT website FROM leads WHERE id = ?", (lead_id,), one=True)
    flash(f"Found {len(found)} email address{'es' if len(found) != 1 else ''}." if found
          else "No email found on their website." if lead["website"] else "Couldn't find their website.",
          "success" if found else "error")
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/use-email", methods=["POST"])
@login_required
def use_email(lead_id):
    lead = _get_lead(lead_id)
    email = request.form.get("email", "").strip().lower()
    if email and email != lead["email"]:
        execute("UPDATE leads SET email = ?, email_status = 'confirmed', updated_at = ? WHERE id = ?", (email, now_iso(), lead_id))
        activity.log(lead_id, "updated", f"Email: {email}")
        # If the website showed who this address belongs to, make them the contact person.
        picked = next((c for c in stored_candidates(lead) if c["email"] == email), None)
        if picked and picked.get("name"):
            execute("UPDATE leads SET contact_name = ?, contact_role = ? WHERE id = ?",
                    (picked["name"], picked.get("role") or None, lead_id))
            activity.log(lead_id, "updated", f"Contact: {picked['name']}" + (f", {picked['role']}" if picked.get("role") else ""))
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/tours", methods=["POST"])
@login_required
def add_tour(lead_id):
    _get_lead(lead_id)
    tour_id = parse_tour_id(request.form.get("tour_id"))
    if tour_id:
        add_leads([lead_id], tour_id)
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/tours/<int:tour_id>/remove", methods=["POST"])
@login_required
def remove_tour(lead_id, tour_id):
    _get_lead(lead_id)
    remove_leads([lead_id], tour_id)
    return redirect(url_for("leads.detail", lead_id=lead_id))


@bp.route("/<int:lead_id>/delete", methods=["POST"])
@login_required
def delete(lead_id):
    lead = _get_lead(lead_id)
    if not is_admin():
        abort(403)
    execute("DELETE FROM leads WHERE id = ?", (lead_id,))
    activity.log(None, "deleted", f"Deleted lead “{lead['name']}”")
    flash(f"Deleted {lead['name']}.", "success")
    return redirect(url_for("leads.index"))


@bp.route("/bulk", methods=["POST"])
@login_required
def bulk():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    if request.form.get("all_matching") == "1":
        # "Select all N matching leads": every lead the list's filters match, on every page.
        where, params = _filters(MultiDict(parse_qsl(request.form.get("filter_query", ""))))
        ids = [r["id"] for r in query(f"SELECT l.id FROM leads l WHERE {where}", params)]
    action = request.form.get("action")
    back = request.form.get("back") or url_for("leads.index")
    if not back.startswith("/") or back.startswith("//"):
        back = url_for("leads.index")
    if not ids:
        flash("Select at least one lead first.", "error")
        return redirect(back)
    n = len(ids)
    if action == "assign":
        owner = request.form.get("owner_id")
        owner_id = g.user["id"] if owner == "me" else (int(owner) if owner and owner.isdigit() else None)
        name = (query("SELECT name FROM users WHERE id = ?", (owner_id,), one=True) or {"name": "nobody"})["name"] if owner_id else "nobody"
        for lead_id in ids:
            execute("UPDATE leads SET owner_id = ?, updated_at = ? WHERE id = ?", (owner_id, now_iso(), lead_id), commit=False)
            activity.log(lead_id, "owner_changed", f"Owner → {name}", commit=False)
        get_db().commit()
        flash(f"Assigned {n} lead{'s' if n != 1 else ''} to {name}.", "success")
    elif action == "status":
        new_status = request.form.get("status")
        changed = sum(change_status(lead, new_status) for lead in
                      query(f"SELECT * FROM leads WHERE id IN ({','.join('?' * n)})", ids))
        flash(f"Updated {changed} lead{'s' if changed != 1 else ''}.", "success")
    elif action == "enroll":
        # Never schedule a batch straight away: show who gets what, and when, first.
        from .outbox import confirm_page
        return confirm_page(ids, request.form.get("campaign_id", type=int), back, request.form.get("tour_id", type=int))
    elif action in ("tour_add", "tour_remove"):
        tour = get_tour(parse_tour_id(request.form.get("tour_id")))
        if tour is None:
            flash("Choose a tour.", "error")
            return redirect(back)
        if action == "tour_add":
            changed = add_leads(ids, tour["id"], user_id=g.user["id"])
            already = n - changed
            flash(f"Added {changed} lead{'s' if changed != 1 else ''} to “{tour['name']}”"
                  + (f" ({already} {'were' if already != 1 else 'was'} already on it)." if already else "."), "success")
        else:
            changed = remove_leads(ids, tour["id"], user_id=g.user["id"])
            flash(f"Removed {changed} lead{'s' if changed != 1 else ''} from “{tour['name']}”.", "success")
    elif action == "find_emails":
        submit(enrich_many, ids, user_id=g.user["id"])
        flash(f"Looking for emails on {n} website{'s' if n != 1 else ''} in the background. Refresh in a minute.", "success")
    elif action == "delete":
        if not is_admin():
            abort(403)
        names = [r["name"] for r in query(f"SELECT name FROM leads WHERE id IN ({','.join('?' * n)})", ids)]
        execute(f"DELETE FROM leads WHERE id IN ({','.join('?' * n)})", ids)
        activity.log(None, "deleted", f"Deleted {n} leads: " + ", ".join(names[:10]) + ("…" if n > 10 else ""))
        flash(f"Deleted {n} lead{'s' if n != 1 else ''}.", "success")
    else:
        flash("Choose an action.", "error")
    return redirect(back)
