"""Login, logout, first-time setup and the member's own account page."""
import time

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for

from .. import auth
from ..db import scalar
from ..seed import seed_default_campaigns
from ..settings_store import set_settings

bp = Blueprint("auth", __name__)


@bp.before_app_request
def load_user():
    auth.load_logged_in_user()


def _safe_next(target):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("dashboard.index")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if scalar("SELECT COUNT(*) FROM users") == 0:
        return redirect(url_for("auth.setup"))
    if request.method == "POST":
        user = auth.authenticate(request.form.get("email", ""), request.form.get("password", ""))
        if user is None:
            time.sleep(0.5)  # slow down password guessing
            flash("That email and password don't match an active member.", "error")
        else:
            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            return redirect(_safe_next(request.args.get("next")))
    return render_template("auth/login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    """First run only: create the first admin and the group's basic details."""
    if scalar("SELECT COUNT(*) FROM users") > 0:
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        form = request.form
        try:
            user_id = auth.create_user(form.get("email", ""), form.get("name", ""), form.get("password", ""), role="admin")
        except ValueError as exc:
            flash(str(exc), "error")
            return render_template("auth/setup.html", form=form)
        set_settings(
            {
                "group_name": form.get("group_name", "").strip() or "Our A Cappella Group",
                "mailing_address": form.get("mailing_address", "").strip(),
                "home_base": form.get("home_base", "").strip(),
                "timezone": form.get("timezone", "America/New_York").strip() or "America/New_York",
            }
        )
        seed_default_campaigns(user_id)
        session.clear()
        session.permanent = True
        session["user_id"] = user_id
        flash("You're all set. Next: invite your group under Settings → Members, and connect the group email.", "success")
        return redirect(url_for("dashboard.index"))
    return render_template("auth/setup.html", form={})


@bp.route("/account", methods=["GET", "POST"])
@auth.login_required
def account():
    if request.method == "POST":
        user = auth.authenticate(g.user["email"], request.form.get("current_password", ""))
        new = request.form.get("new_password", "")
        if user is None:
            flash("Your current password is incorrect.", "error")
        elif new != request.form.get("confirm_password", ""):
            flash("The new passwords don't match.", "error")
        else:
            try:
                auth.set_password(g.user["id"], new)
                flash("Password updated.", "success")
                return redirect(url_for("auth.account"))
            except ValueError as exc:
                flash(str(exc), "error")
    return render_template("auth/account.html")
