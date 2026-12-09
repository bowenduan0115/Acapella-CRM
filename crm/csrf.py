"""Minimal CSRF protection: every POST form must include `{{ csrf_field() }}`."""
import hmac
import secrets

from flask import abort, request, session
from markupsafe import Markup

# Endpoints protected by their own signed token instead (e.g. one-click unsubscribe).
EXEMPT_ENDPOINTS = {"public.unsubscribe"}


def get_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


def csrf_field():
    return Markup(f'<input type="hidden" name="_csrf" value="{get_token()}">')


def init_app(app):
    @app.before_request
    def check_csrf():
        if app.config.get("CSRF_DISABLED") or request.method != "POST":
            return
        if request.endpoint in EXEMPT_ENDPOINTS:
            return
        expected = session.get("_csrf")
        sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
        if not expected or not sent or not hmac.compare_digest(expected, sent):
            abort(400, "Your session expired — go back, refresh the page and try again.")

    @app.context_processor
    def inject():
        return {"csrf_field": csrf_field, "csrf_token": get_token}
