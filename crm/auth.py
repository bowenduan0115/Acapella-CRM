"""Users, passwords and access control."""
import functools
import secrets

from flask import abort, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import execute, now_iso, query, scalar

MIN_PASSWORD_LENGTH = 8


def load_logged_in_user():
    user_id = session.get("user_id")
    g.user = None
    if user_id is not None:
        g.user = query("SELECT * FROM users WHERE id = ? AND active = 1", (user_id,), one=True)
        if g.user is None:
            session.clear()


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            if scalar("SELECT COUNT(*) FROM users") == 0:
                return redirect(url_for("auth.setup"))
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @functools.wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if g.user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def is_admin():
    return g.get("user") is not None and g.user["role"] == "admin"


def generate_temp_password():
    return secrets.token_urlsafe(9)


def create_user(email, name, password, role="member"):
    email = email.strip().lower()
    if not email or "@" not in email:
        raise ValueError("Enter a valid email address.")
    if not name.strip():
        raise ValueError("Enter a name.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Passwords need at least {MIN_PASSWORD_LENGTH} characters.")
    if query("SELECT id FROM users WHERE email = ?", (email,), one=True):
        raise ValueError("A member with that email already exists.")
    return execute(
        "INSERT INTO users (email, name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
        (email, name.strip(), generate_password_hash(password), role, now_iso()),
    )


def set_password(user_id, password):
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Passwords need at least {MIN_PASSWORD_LENGTH} characters.")
    execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(password), user_id))


def authenticate(email, password):
    user = query("SELECT * FROM users WHERE email = ? AND active = 1", (email.strip().lower(),), one=True)
    if user and check_password_hash(user["password_hash"], password):
        execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_iso(), user["id"]))
        return user
    return None


def active_users():
    return query("SELECT id, name, email, role FROM users WHERE active = 1 ORDER BY name")


def admin_count():
    return scalar("SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1")
