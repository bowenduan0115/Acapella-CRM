"""Pages that don't need a login: the unsubscribe link in every email."""
import hmac

from flask import Blueprint, abort, render_template, request

from .. import activity
from ..db import execute, now_iso, query
from ..mailer import unsubscribe_token
from ..outreach import stop_enrollments
from ..settings_store import get_setting

bp = Blueprint("public", __name__)


@bp.route("/u/<int:lead_id>/<token>", methods=["GET", "POST"])
def unsubscribe(lead_id, token):
    if not hmac.compare_digest(token, unsubscribe_token(lead_id)):
        abort(404)
    lead = query("SELECT * FROM leads WHERE id = ?", (lead_id,), one=True)
    if lead is None:
        abort(404)
    done = bool(lead["opted_out"])
    if request.method == "POST" and not done:
        execute("UPDATE leads SET opted_out = 1, status = 'do_not_contact', updated_at = ? WHERE id = ?", (now_iso(), lead_id))
        activity.log(lead_id, "opted_out", "Unsubscribed using the link in our email", user_id=None)
        stop_enrollments(lead_id, "opted_out")
        done = True
    return render_template("public/unsubscribe.html", lead=lead, done=done, group_name=get_setting("group_name"))
