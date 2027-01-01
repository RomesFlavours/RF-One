"""Isolated, no-password UAT preview for Communications Desk.

An unguessable link authorizes a browser session without a login screen.
This service does NOT import RF-One's general app, connect to its database,
or expose any other RF-One route. Only staging-only synthetic data is used.
"""
from __future__ import annotations

from contextlib import nullcontext
import hmac
import os
import secrets
from types import SimpleNamespace

from flask import Flask, abort, redirect, request, session, url_for

from communications_routes import register_communications_routes

app = Flask(__name__, template_folder="templates")
_cookie_key = os.getenv("COMMUNICATIONS_PREVIEW_COOKIE_KEY", "").strip()
_access_token = os.getenv("COMMUNICATIONS_PREVIEW_ACCESS_TOKEN", "").strip()
if len(_cookie_key) < 32 or len(_access_token) < 32:
    raise RuntimeError("Preview session and access token must be configured securely.")
app.secret_key = _cookie_key
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 14,
    MAX_CONTENT_LENGTH=32 * 1024,
)


@app.get("/health")
def health():
    return "communications preview ok", 200, {"Content-Type": "text/plain"}


@app.before_request
def enforce_link_only_preview():
    if request.path == "/health":
        return None
    supplied = request.args.get("preview", "")
    if request.method == "GET" and supplied and hmac.compare_digest(supplied, _access_token):
        session.clear()
        session.permanent = True
        session["preview_allowed"] = True
        session["csrf"] = secrets.token_urlsafe(32)
        return redirect(url_for("communications_home"), code=302)
    if not session.get("preview_allowed"):
        abort(403, description="Use the private UAT link to open this test workspace.")
    return None


@app.after_request
def prevent_sensitive_caching(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.context_processor
def inject_preview_context():
    return {"csrf_token": lambda: session.get("csrf", "")}


def csrf_required():
    actual = request.form.get("csrf_token", "")
    expected = session.get("csrf", "")
    if not expected or not actual or not hmac.compare_digest(expected, actual):
        abort(400, description="Invalid UAT request token.")


@app.route("/")
def home():
    return redirect(url_for("communications_home"))


def _preview_account(_db):
    return SimpleNamespace(is_owner=True, is_admin=False, display_name="UAT Reviewer")


register_communications_routes(
    app,
    require_login=lambda view: view,
    load_current_account=_preview_account,
    SessionFactory=lambda: nullcontext(None),
    require_csrf=csrf_required,
)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080)
