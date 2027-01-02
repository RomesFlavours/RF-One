"""RF-One Web — the general RF-One entry point (V1: accounts + Domain
access shell).

This is the common front door RF-One is intended to grow into: a login,
one Home page listing the Domains an account may enter, and an Admin area
for managing accounts and their Domain access. It does NOT own or replace
any existing Domain application (`Tips/app.py`, `Training/`) — moving
their actual routes/authentication in here is an explicit, separate future
task (see the task's own §15).

Follows the same small-local-Flask-app convention `Tips/app.py`/
`Selection/app.py`/`Training`'s own files already establish: server-
rendered Jinja2 templates, no JS framework/build step, one shared
operational database via `get_database_url()`.

Architectural rule (learned from the Training deployment crash-loop
incident): importing this module must never run Alembic or write to the
database. `db.py` only builds an engine/session factory; migrations and
account bootstrap (`create_admin.py`) are explicit, operator-invoked steps,
never repeated per Gunicorn worker.
"""

from __future__ import annotations

import os
from time import time as _security_time
import sys
from functools import wraps

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_DATA_STORE_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "RF-One Data Store"))
if _DATA_STORE_DIR not in sys.path:
    sys.path.insert(0, _DATA_STORE_DIR)

from flask import Flask, abort, flash, g, redirect, render_template, request, send_from_directory, url_for, session  # noqa: E402

import auth  # noqa: E402
from auth import (  # noqa: E402
    current_account_id, get_csrf_token, load_current_account, log_in, log_out,
    require_admin, require_csrf, require_login,
)
from db import SessionFactory  # noqa: E402
from email_routes import register_email_routes  # noqa: E402
from domain_registry import DOMAINS, DOMAINS_BY_CODE, SELECTION_OLD_LINK, TIPS_HOME_URL  # noqa: E402
from rfone_data_store import display_format  # noqa: E402
from rfone_data_store import public_entry  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from interview_routes import home_state as interview_home_state, register_interview_routes  # noqa: E402
from sqlalchemy import select  # noqa: E402
from rfone_data_store import legal_entity_service  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store import rfone_recovery_service as recovery_service  # noqa: E402
from rfone_data_store import rfone_web_session as shared_session  # noqa: E402
from rfone_data_store.technical import account_email as ses_email  # noqa: E402
from compensation_routes import register_compensation_routes  # noqa: E402
from workweek_settings_routes import register_workweek_settings_routes  # noqa: E402
from clover_download_settings_routes import register_clover_download_settings_routes  # noqa: E402
from organizational_responsibility_routes import register_organizational_responsibility_routes  # noqa: E402
from bank_routes import register_bank_routes  # noqa: E402
from tips_validation_routes import register_tips_validation_routes  # noqa: E402
from clover_acquisition_routes import register_clover_acquisition_routes  # noqa: E402
from restaurant_wines_routes import register_restaurant_wines_routes  # noqa: E402
from projects_routes import register_projects_routes  # noqa: E402
from management_routes import register_management_routes, home_dashboard  # noqa: E402
from dev_journal_routes import register_dev_journal_routes  # noqa: E402
from employee_directory_routes import register_employee_directory_routes  # noqa: E402
import training_integration  # noqa: E402

app = Flask(__name__)
app.config["RFONE_MYRF_RELEASE_MODE"] = os.environ.get("RFONE_MYRF_RELEASE_MODE", "released")

# The persistent Flask secret, from Secrets Manager in production
# (RFONE_FLASK_SECRET_KEY) — never generated randomly here, unlike Tips's
# own (pre-existing, unrelated) `os.urandom(24)` fallback: a general-shell
# session cookie signed with a secret that changes on every restart would
# silently log every operator out on each deploy. Local tests set
# RFONE_WEB_TEST_SECRET_KEY explicitly instead of the real production var.
_TEST_SECRET_ENV_VAR = "RFONE_WEB_TEST_SECRET_KEY"
_secret_key = os.environ.get("RFONE_FLASK_SECRET_KEY") or os.environ.get(_TEST_SECRET_ENV_VAR)
if not _secret_key:
    raise RuntimeError(
        "RFONE_FLASK_SECRET_KEY is not set. RF-One Web never generates a random "
        f"secret automatically. For local development/tests, set {_TEST_SECRET_ENV_VAR} "
        "explicitly instead."
    )
app.secret_key = _secret_key
register_email_routes(app, SessionFactory=SessionFactory,
                      load_current_account=load_current_account, require_csrf=require_csrf,
                      get_timezone=lambda: inject_site_timezone()['tz'])

# HTTPS-only cookies: App Runner terminates TLS at the edge, so the app
# itself is always reached over HTTPS in any real deployment — the session
# cookie must never be sent over a plain-HTTP fallback. Never disabled by
# an environment flag: there is no supported production configuration
# where this app is served over HTTP.
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)


@app.before_request
def _send_direct_visits_to_the_official_entry():
    """A person who reaches this service's technical App Runner hostname is
    sent to the same page on RF-One's official address
    (`rfone_data_store.public_entry`, UI_OFFICIAL_ENTRY_AND_LOCAL_DAYS_001)."""
    target = public_entry.official_redirect(request.method, request.headers, request.full_path)
    if target is not None:
        return redirect(target, code=301)
    return None


@app.context_processor
def inject_csrf():
    return {"csrf_token": get_csrf_token}


@app.context_processor
def inject_local_environment():
    """`local_env`: which PC, database, code and AI mode this page runs on —
    only when the server was started by the local Bank environment
    ("Avvia Bank", 03 Software/Infrastructure/Bank Local Environment), which
    sets RFONE_LOCAL_ENV_*; None everywhere else (AWS, tests)."""
    pc = os.environ.get("RFONE_LOCAL_ENV_PC")
    if not pc:
        return {"local_env": None}
    from rfone_data_store.bank_reconciliation import ai_rules
    provider, model = ai_rules.active_ai_description()
    mode = ai_rules.ai_mode()
    return {"local_env": {
        "pc": pc, "kind": os.environ.get("RFONE_LOCAL_ENV_KIND", "WORK"),
        "label": os.environ.get("RFONE_LOCAL_ENV_LABEL", ""), "db": os.environ.get("RFONE_LOCAL_ENV_DB", ""),
        "generation": os.environ.get("RFONE_LOCAL_ENV_GENERATION", ""),
        "code": os.environ.get("RFONE_LOCAL_ENV_CODE", ""),
        "ai": ("SESSION Claude Code (VS Code) — no call to an AI provider" if mode == ai_rules.AI_MODE_SESSION
               else f"PROVIDER {provider} · {model or 'no model configured'}"),
    }}


# UI_NAVIGATION_AND_LOCAL_TIME_001 — RF-One UI Rules
# (`03 Software/Shared UI/UI Rules.md`): times in the Location's local time,
# employees as "Surname I.", one shared formatter for every RF-One app.
app.jinja_env.filters["local_dt"] = display_format.local_datetime
app.jinja_env.filters["short_name"] = display_format.employee_short_name
app.jinja_env.filters["first_name_initial"] = display_format.employee_first_name_initial
app.jinja_env.globals["zone_label"] = display_format.zone_label
app.jinja_env.globals["tips_home_url"] = TIPS_HOME_URL
app.jinja_env.globals["selection_old_link"] = SELECTION_OLD_LINK
# The first breadcrumb level, named the same in every app hosting shared
# templates (Training's): RF-One Web's own Home here.
app.jinja_env.globals["rfone_home_url"] = lambda: url_for("home")


@app.context_processor
def inject_site_timezone():
    """`tz`: the zone every time on an RF-One Web page is shown in, unless
    the page sets its own (RF-One UI Rules §1) — the IANA timezone of the
    Restaurant's own Clover Location, the same Location Tips and Clover
    Acquisition use. None -> the formatter shows UTC and says so."""
    with SessionFactory() as db:
        restaurant = db.scalars(select(m.Restaurant).order_by(m.Restaurant.id)).first()
        if restaurant is None:
            return {"tz": None}
        tz_name = db.scalars(
            select(m.Location.timezone)
            .join(m.RestaurantLocation, m.RestaurantLocation.location_id == m.Location.id)
            .join(m.SourceSystem, m.SourceSystem.id == m.Location.source_system_id)
            .where(m.RestaurantLocation.restaurant_id == restaurant.id, m.SourceSystem.code == "CLOVER")
        ).first()
        return {"tz": tz_name}


# ---------------------------------------------------------------------------
# Email verification / password recovery — shared helpers for every route
# below that issues a code (account creation, profile email add/change,
# forgot-password). One sender address for the whole application
# (RFONE_EMAIL_FROM_ADDRESS) — never a caller-chosen or recipient-derived
# address (see `ses_email.py`'s own docstring for why).
# ---------------------------------------------------------------------------

EMAIL_FROM_ADDRESS = os.environ.get("RFONE_EMAIL_FROM_ADDRESS", "")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

_VERIFICATION_EMAIL_SUBJECT = "Your RF-One verification code"
_VERIFICATION_EMAIL_BODY = (
    "Your RF-One verification code is: {code}\n\n"
    "This code expires in 10 minutes. If you did not request this, you can ignore this email."
)
_PASSWORD_RESET_EMAIL_SUBJECT = "Your RF-One password reset code"
_PASSWORD_RESET_EMAIL_BODY = (
    "Your RF-One password reset code is: {code}\n\n"
    "This code expires in 10 minutes. If you did not request a password reset, you can ignore this "
    "email — your password has not been changed."
)
_PASSWORD_CHANGED_EMAIL_SUBJECT = "Your RF-One password was changed"
_PASSWORD_CHANGED_EMAIL_BODY = (
    "This is a confirmation that the password for your RF-One account (username: {username}) was just "
    "changed. If you did not make this change, contact an RF-One administrator immediately."
)


def _client_ip() -> str | None:
    """App Runner terminates TLS at the edge and proxies to the container;
    the first `X-Forwarded-For` entry is the real client. Used only as a
    soft rate-limit signal (`recovery_service`'s per-IP cap) — never for
    any access-control decision."""
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr


def _issue_and_send_code(db, *, account: "m.RFOneAccount", purpose: str, target_email: str, subject: str, body_template: str) -> None:
    """Issues a code (committing it immediately, on its own, before any
    email-sending attempt) and emails it. Raises
    `recovery_service.RateLimitedError` if refused by the cooldown/hourly
    caps — callers decide for themselves whether that must stay invisible
    (forgot-password: task requires the SAME generic response regardless)
    or may be shown directly (the authenticated profile "resend" action).
    A subsequent SES failure is swallowed here: the code was already
    issued and is still usable (e.g. via a resend) even if this particular
    send attempt failed — callers must never show `EmailSendError`'s own
    text to the end user."""
    code = recovery_service.issue_code(
        db, account=account, purpose=purpose, target_email=target_email,
        flask_secret_key=app.secret_key, request_ip=_client_ip(),
    )
    db.commit()
    try:
        ses_email.send_email(
            to_address=target_email, from_address=EMAIL_FROM_ADDRESS, region_name=AWS_REGION,
            subject=subject, text_body=body_template.format(code=code),
        )
    except ses_email.EmailSendError:
        pass


# ---------------------------------------------------------------------------
# Shared RF-One branding — same "sibling module, served via
# send_from_directory" pattern Tips's own `shared_brand_logo` route already
# uses. Never copied into this app's own `static/`.
# ---------------------------------------------------------------------------

_SHARED_UI_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "Shared UI"))
_SHARED_BRAND_LOGOS_DIR = os.path.join(_SHARED_UI_DIR, "brand", "logos")


def _brand_logo_filename() -> str | None:
    if not os.path.isdir(_SHARED_BRAND_LOGOS_DIR):
        return None
    for name in sorted(os.listdir(_SHARED_BRAND_LOGOS_DIR)):
        if name == ".gitkeep":
            continue
        if os.path.isfile(os.path.join(_SHARED_BRAND_LOGOS_DIR, name)):
            return name
    return None


@app.route("/shared-brand/logos/<path:filename>")
def shared_brand_logo(filename: str):
    return send_from_directory(_SHARED_BRAND_LOGOS_DIR, filename)


@app.context_processor
def inject_brand_logo():
    return {"brand_logo_filename": _brand_logo_filename()}


# ---------------------------------------------------------------------------
# Training integration — mounts Training's EXISTING, unmodified blueprint
# (single-login: see `training_integration.py`'s own module docstring for
# how requests are silently authorized against the current RF-One session,
# so Training's own login form is never shown for an RF-One-integrated
# account) and the same unauthenticated dish-guide route Tips already
# exposes, kept working here for consistency within this application too.
# ---------------------------------------------------------------------------

_training_bp = training_integration.install_training_blueprint()
app.register_blueprint(_training_bp)


@app.before_request
def _training_sso_gate():
    return training_integration.enforce_training_sso(auth, SessionFactory)


_TRAINING_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "Training"))


@app.route("/training/menu")
def training_menu():
    return send_from_directory(_TRAINING_DIR, "RF-One-Training.html")


# ---------------------------------------------------------------------------
# Login / logout
# ---------------------------------------------------------------------------


def _safe_next(target: str | None) -> str | None:
    """A post-login destination inside this application only: a local path
    ("/..."), never another host ("//host", "http://..."), so `next` can
    never send a person elsewhere (CLOVER_ACQUISITION_IDENTITY_001 §3)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    return target


@app.route("/login", methods=["GET", "POST"])
def login():
    next_target = _safe_next(request.values.get("next"))
    if current_account_id() is not None:
        return redirect(next_target or url_for("home"))

    if request.method == "POST":
        require_csrf()
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        with SessionFactory() as db:
            result = account_service.verify_login(db, username, password)
        if result.account is None:
            flash(result.error or "Invalid username or password.", "error")
            return render_template("login.html", next_target=next_target), 401
        log_in(result.account.id, result.account.session_version)
        # Verified password is a fresh authentication for passkey enrollment.
        session['rf_fresh'] = result.account.id
        session['rf_time'] = _security_time()
        return redirect(next_target or url_for("home"))

    return render_template("login.html", next_target=next_target)


@app.route("/logout", methods=["POST"])
@require_login
def logout():
    require_csrf()
    log_out()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Home
# ---------------------------------------------------------------------------

# Home presentation rules (Product Owner, 2026-09-25) — not Domain
# definitions: `domain_registry` is unchanged.
#   * Selection is Work in progress: its registry name says so and its link
#     is the provisional `selection_work_in_progress` page. Every other
#     Domain on Home counts as operational.
#   * Bank is presented under Administration instead of as a Domain.
_HOME_WORK_IN_PROGRESS_CODES: frozenset[str] = frozenset()  # Selection released (SELECTION_AWS_PUBLISH_001)
_HOME_ADMINISTRATION_CODES = frozenset({"BANK", "CLOVER_ACQUISITION", "EMPLOYEES"})
# System-level services, shown in their own "Services" block, never as a Domain.
_HOME_SERVICE_CODES = frozenset({"DEV_JOURNAL"})


@app.route("/", strict_slashes=False)
@require_login
def home():
    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None:
            log_out()
            return redirect(url_for("login"))

        access_rows = account_service.list_domain_access_for_account(db, account.id)
        enabled_codes = {row.domain_code for row in access_rows if row.enabled}
        # Home presentation only: operational Domains first, then Work in
        # progress ones, each group alphabetical. Bank is shown under
        # Administration, not as a Domain, with the same access rule.
        domains_view = sorted(
            (d for d in DOMAINS if d.code in enabled_codes
             and d.code not in _HOME_ADMINISTRATION_CODES and d.code not in _HOME_SERVICE_CODES),
            key=lambda d: (d.code in _HOME_WORK_IN_PROGRESS_CODES, d.display_name.casefold()),
        )

        release_only = app.config.get("RFONE_MYRF_RELEASE_MODE") != "operational"
        if release_only:
            domains_view = [d for d in domains_view if d.code != "MANAGEMENT"]
        dashboard = home_dashboard(db, account, release_only=release_only)
        # Shift is its own released MyRF module card, visible only when its
        # actual Registry location/FOH/BOH route authorization succeeds.
        # Use the same server-side gate as the destination page (not an
        # unrelated MANAGEMENT/domain permission or presentation flag).
        from rf_shift import authorized_sites as shift_authorized_sites
        shift_available = bool(shift_authorized_sites(db, account))
        # SHIFT is now a real Registry Domain, not a manually inserted card.
        # Never show a card if this account has no authorized WP/MD scope.
        # The Owner and RF-One admins retain their prior global Shift rights.
        if shift_available and (account.is_owner or account.is_admin):
            enabled_codes.add("SHIFT")
        domains_view = [domain for domain in domains_view
                        if domain.code != "SHIFT" or shift_available]
        if shift_available and (account.is_owner or account.is_admin):
            shift_domain = DOMAINS_BY_CODE["SHIFT"]
            if all(domain.code != "SHIFT" for domain in domains_view):
                domains_view.append(shift_domain)
                domains_view.sort(key=lambda domain: domain.display_name.casefold())
        return render_template(
            "home.html", account=account, domains_view=domains_view, dashboard=dashboard,
            shift_available=shift_available,
            # Released = operational (see the rules above): the card's colour
            # follows this, never a per-Domain choice in the template.
            work_in_progress_codes=_HOME_WORK_IN_PROGRESS_CODES,
            bank_available="BANK" in enabled_codes,
            clover_acquisition_available="CLOVER_ACQUISITION" in enabled_codes,
            dev_journal_available="DEV_JOURNAL" in enabled_codes,
            employees_available="EMPLOYEES" in enabled_codes,
            **interview_home_state(db, account),
        )


def require_domain_access(domain_code: str):
    """Decorator factory: the SAME server-side check Home already uses to
    decide which Domain cards to show (`RFOneAccountDomainAccess`,
    enabled=True) — reused here, not a new authorization mechanism, to gate
    the actual destination route too. An account must be ACTIVE and hold an
    ENABLED access row for `domain_code`; anything else gets a 403 (never a
    redirect that would confirm the route exists to an unauthorized caller,
    matching `require_admin`'s own convention). This is what makes the
    Home filtering meaningful — a Domain link is never itself the access
    control (task: "Il collegamento nella Home filtrato per Domain non
    protegge da solo la destinazione").

    ACCOUNT_ITEM_ACCESS_001: when the requested path belongs to one of the
    Domain's items (`domain_registry`), the account must also be allowed
    that item — the same rule the navigation uses to hide it, so a hidden
    item is closed by direct URL too, for its pages and its operations."""
    domain = DOMAINS_BY_CODE.get(domain_code)

    def decorator(view):
        @wraps(view)
        @require_login
        def wrapped(*args, **kwargs):
            with SessionFactory() as db:
                account = load_current_account(db)
                if account is None:
                    log_out()
                    return redirect(url_for("login", next=request.path))
                # The one Domain rule, shared with Tips (`rfone_web_session`).
                if not shared_session.account_may_enter_domain(db, account, domain_code):
                    abort(403)
                item = domain.item_for_path(request.path) if domain else None
                if item is not None and not shared_session.account_may_use_domain_item(
                    db, account, domain_code, item.code,
                ):
                    abort(403)
            return view(*args, **kwargs)
        # Lets a test prove that every route of an item is gated.
        wrapped.rfone_domain_gate = domain_code
        return wrapped
    return decorator


def _allowed_items(domain_code: str):
    """The current account's usable items of `domain_code`, in registry
    order — computed once per request."""
    cache = g.setdefault("rfone_allowed_items", {})
    if domain_code not in cache:
        domain = DOMAINS_BY_CODE[domain_code]
        with SessionFactory() as db:
            allowed = set(shared_session.allowed_domain_items(
                db, load_current_account(db), domain_code, [i.code for i in domain.items],
            ))
            if domain_code == "MANAGEMENT" and not shared_session.account_is_domain_admin(db, load_current_account(db), domain_code):
                allowed.discard("control")
        cache[domain_code] = [i for i in domain.items if i.code in allowed]
    return cache[domain_code]


def domain_entry(domain_code: str) -> str | None:
    """Where a Domain is entered from Home or a breadcrumb: its first usable
    item (the Domain's own landing page when the whole Domain is granted),
    or the registry `link` for a Domain without items."""
    domain = DOMAINS_BY_CODE[domain_code]
    if not domain.items:
        return domain.link
    items = _allowed_items(domain_code)
    return url_for(items[0].endpoint) if items else None


# Template globals, not a context processor, so imported macro files
# (`_bank_macros.html`) see them too: `domain_nav(code)` — (item code, label,
# URL) of the items the account may use, for a Domain's own navigation;
# `may_use_item(code, item)`; `domain_entry(code)`. All read the one item
# list in `domain_registry`.
app.jinja_env.globals.update(
    domain_nav=lambda code: [(i.code, i.label, url_for(i.endpoint)) for i in _allowed_items(code)],
    may_use_item=lambda code, item: any(i.code == item for i in _allowed_items(code)),
    domain_entry=domain_entry,
)


# ---------------------------------------------------------------------------
# Selection — still a provisional "Work in progress" page (task: publish
# only what's actually ready; Selection's real app is not routed here
# unless/until it has its own usable server-side auth — see the
# domain_registry.py comment on SELECTION for the current decision).
# ---------------------------------------------------------------------------


@app.route("/selection")
@require_domain_access("SELECTION")
def selection_work_in_progress():
    return render_template("work_in_progress.html", title="Selection")


# ---------------------------------------------------------------------------
# Compensation — V1 operational application (manual Payroll Handoff).
# Replaces the former "Work in progress" page. Every route is defined in
# `compensation_routes.py` and gated the same way as every other
# destination here: `require_domain_access("COMPENSATION")`.
# ---------------------------------------------------------------------------

register_compensation_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)

# Settings > Workweek (COMPENSATION_PERIOD_SUMMARY_001) — the shared
# Restaurant Workweek start, read by every per-week function.
register_workweek_settings_routes(
    app, require_admin=require_admin, SessionFactory=SessionFactory,
    require_csrf=require_csrf, load_current_account=load_current_account,
)

# Settings > Clover download (CLOVER_ACQUISITION_ENGINE_001) — the one daily
# time of the shared Clover acquisition engine, and each site's outcome.
register_clover_download_settings_routes(
    app, require_admin=require_admin, SessionFactory=SessionFactory,
    require_csrf=require_csrf, load_current_account=load_current_account,
)

# ---------------------------------------------------------------------------
# Organization — Organizational Responsibility + Attention Management (TASK_
# ATTENTION_ORG_RUNTIME §12). Since ACCOUNT_ITEM_ACCESS_001 its own Domain
# (`require_domain_access("ORGANIZATION")`, per item); every change stays
# reserved to administrators. Never the eventual end-user Attention Inbox
# (see `organizational_responsibility_routes.py`'s own module docstring for
# the full boundary statement).
# ---------------------------------------------------------------------------

register_organizational_responsibility_routes(
    app, require_admin=require_admin, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    require_csrf=require_csrf, load_current_account=load_current_account,
)


# ---------------------------------------------------------------------------
# Bank Reconciliation — Canonical Financial Model Convergence (Phases 1-6B,
# FINANCIAL_MODEL_CONVERGENCE_001). Manual CSV import (Chase, First
# Citizens) and PayPal acquisition, normalized into the canonical
# PaymentInstrument/FinancialTransaction ledger; the Bank Recognition
# Expert System, Kermali Monthly Accountant Export, and automatic
# cross-ledger internal-transfer matching (Phase 6B). Gated the same way
# as every other destination here: `require_domain_access("BANK")`.
# ---------------------------------------------------------------------------

register_bank_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)


# ---------------------------------------------------------------------------
# Tips — period validation only (TIPS_AWS_FINALIZATION_WORKFLOW_001). The
# human step that turns a CALCULATED Tips period FINAL needs the RF-One
# login, which only reaches this host; everything else in Tips stays in the
# Tips app. Gated by `require_domain_access("TIPS")` + CSRF — see
# `tips_validation_routes.py`'s own module docstring.
# ---------------------------------------------------------------------------

register_tips_validation_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)


# ---------------------------------------------------------------------------
# Clover Acquisition (CLOVER_ACQUISITION_IDENTITY_001) — Sync Now and
# Historical Backfill, startable only by a signed-in account holding the
# CLOVER_ACQUISITION access. See `clover_acquisition_routes.py`.
# ---------------------------------------------------------------------------

# How accepted acquisition jobs are started: `None` = the deployment's
# configured launcher (`RFONE_CLOVER_JOB_LAUNCHER`); tests replace it.
clover_job_launcher = None

register_clover_acquisition_routes(
    app, SessionFactory=SessionFactory, load_current_account=load_current_account,
    require_csrf=require_csrf, log_out=log_out, get_launcher=lambda: clover_job_launcher,
)


# ---------------------------------------------------------------------------
# Restaurant > Wines (RESTAURANT_WINES_FIRST_RELEASE_001) — wine types, the
# purchasable catalog and each Entity's Wine lists. See
# `restaurant_wines_routes.py`; gated by `require_domain_access("WINES")`.
# ---------------------------------------------------------------------------

register_restaurant_wines_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)

# POS Mount Dora prototype (POS_MD_PROTOTYPE_001).
from pos_routes import register_pos_routes  # noqa: E402
register_pos_routes(app, SessionFactory=SessionFactory, require_domain_access=require_domain_access,
                    load_current_account=load_current_account, require_csrf=require_csrf)

register_employee_directory_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)


# ---------------------------------------------------------------------------
# MyRF Project Management — Projects, a Project's plan and its read-only
# Gantt. Gated by `require_domain_access("PROJECTS")` + CSRF; see
# `projects_routes.py`.
# ---------------------------------------------------------------------------

register_projects_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory, require_csrf=require_csrf,
)
register_management_routes(app, require_domain_access=require_domain_access, SessionFactory=SessionFactory, require_csrf=require_csrf, load_current_account=load_current_account)


# ---------------------------------------------------------------------------
# Development Journal — a system-level service (`10 System/Development
# Journal/README.md`). See `dev_journal_routes.py`; every page and document
# is gated by `require_domain_access("DEV_JOURNAL")`.
# ---------------------------------------------------------------------------

register_dev_journal_routes(
    app, require_domain_access=require_domain_access, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)


# ---------------------------------------------------------------------------
# Admin — accounts
# ---------------------------------------------------------------------------


@app.route("/admin/accounts")
@require_admin
def admin_accounts():
    return redirect(url_for('role_profiles_home', tab='people'))


@app.route("/admin/accounts/new", methods=["GET", "POST"])
@require_admin
def admin_account_new():
    if request.method == "POST":
        require_csrf()
        username = request.form.get("username", "").strip()
        display_name = request.form.get("display_name", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        password_confirm = request.form.get("password_confirm", "")
        status = "ACTIVE" if request.form.get("status") == "ACTIVE" else "INACTIVE"

        if password != password_confirm:
            flash("Passwords did not match.", "error")
            return render_template("admin_account_form.html", mode="create", account=None), 400
        if not email:
            flash("Email is required for a new account.", "error")
            return render_template("admin_account_form.html", mode="create", account=None), 400

        with SessionFactory() as db:
            try:
                account = account_service.create_account(
                    db, username=username, display_name=display_name, password=password, status=status,
                    email=email, is_admin=request.form.get("is_admin") == "on",
                )
                db.commit()
            except (account_service.UsernameTakenError, account_service.EmailTakenError, ValueError) as exc:
                db.rollback()
                flash(str(exc), "error")
                return render_template("admin_account_form.html", mode="create", account=None), 400

            try:
                _issue_and_send_code(
                    db, account=account, purpose=recovery_service.PURPOSE_EMAIL_VERIFICATION,
                    target_email=account.email, subject=_VERIFICATION_EMAIL_SUBJECT,
                    body_template=_VERIFICATION_EMAIL_BODY,
                )
            except recovery_service.RateLimitedError:
                pass  # cannot happen for a brand-new account's first code; defensive only

        flash(f"Account {display_name!r} created. A verification code has been emailed to {email}.", "info")
        return redirect(url_for("admin_accounts"))

    return render_template("admin_account_form.html", mode="create", account=None)


@app.route("/admin/accounts/<int:account_id>/edit", methods=["GET", "POST"])
@require_admin
def admin_account_edit(account_id: int):
    with SessionFactory() as db:
        account = account_service.get_account(db, account_id)
        if account is None:
            abort(404)
        from registry_navigation import account_return
        profile_person, profile_return = account_return(db, account)

        if request.method == "POST":
            require_csrf()
            display_name = request.form.get("display_name", "").strip()
            status = "ACTIVE" if request.form.get("status") == "ACTIVE" else "INACTIVE"
            # ADMIN_PERMISSIONS_001 — any number of RF-One administrators;
            # the service refuses only what would demote the owner, lock the
            # actor out, or leave no active administrator.
            is_admin = request.form.get("is_admin") == "on"
            try:
                account_service.update_account(
                    db, account, display_name=display_name, status=status,
                    is_admin=is_admin, actor=load_current_account(db),
                )
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                db.refresh(account)
                return render_template("admin_account_form.html", mode="edit", account=account,
                                       actor_id=current_account_id(), profile_person=profile_person, profile_return=profile_return), 400

            flash("Account updated.", "info")
            return redirect(profile_return)

        return render_template("admin_account_form.html", mode="edit", account=account, actor_id=current_account_id(), profile_person=profile_person, profile_return=profile_return)


@app.route("/admin/accounts/<int:account_id>/reset-password", methods=["POST"])
@require_admin
def admin_account_reset_password(account_id: int):
    require_csrf()
    password = request.form.get("password", "")
    password_confirm = request.form.get("password_confirm", "")

    with SessionFactory() as db:
        account = account_service.get_account(db, account_id)
        if account is None:
            abort(404)

        from registry_navigation import account_return
        profile_person, profile_return = account_return(db, account)
        saved = False
        if password != password_confirm:
            flash("Passwords did not match.", "error")
        else:
            try:
                account_service.set_password(db, account, password)
                db.commit()
                saved = True
                flash("Password updated.", "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")

    if saved and account_id == current_account_id():
        # Resetting one's own password invalidates the session. Preserve the
        # canonical return through the existing login instead of losing it.
        log_out()
        flash("Password updated. Sign in again to continue.", "info")
        return redirect(url_for("login", next=profile_return))
    return redirect(profile_return) if saved else redirect(url_for("admin_account_edit", account_id=account_id, from_person=profile_person, _anchor="reset-password"))


@app.route("/admin/accounts/<int:account_id>/access", methods=["GET", "POST"])
@require_admin
def admin_account_access(account_id: int):
    with SessionFactory() as db:
        account = account_service.get_account(db, account_id)
        if account is None:
            abort(404)

        from registry_navigation import account_return
        profile_person, profile_return = account_return(db, account)
        status = 200
        submitted = None
        if request.method == "POST":
            require_csrf()
            try:
                for domain in DOMAINS:
                    # ACCOUNT_ITEM_ACCESS_001: none / the whole Domain / only
                    # the selected items (offered only for a Domain with items).
                    # The earlier form's `enabled_<CODE>=on` still means the whole Domain.
                    legacy = _ACCESS_ALL if request.form.get(f"enabled_{domain.code}") == "on" else _ACCESS_NONE
                    mode = request.form.get(f"access_{domain.code}", legacy)
                    if mode == _ACCESS_SELECTED and not domain.items:
                        mode = _ACCESS_NONE
                    role_code = request.form.get(f"role_{domain.code}", "").strip() or None
                    item_codes = [
                        code for code in request.form.getlist(f"items_{domain.code}") if domain.item(code) is not None
                    ]
                    account_service.set_domain_access(
                        db, account_id=account.id, domain_code=domain.code, enabled=mode != _ACCESS_NONE,
                        role_code=role_code,
                        scope=m.DOMAIN_ACCESS_SCOPE_SELECTED if mode == _ACCESS_SELECTED else m.DOMAIN_ACCESS_SCOPE_ALL,
                        item_codes=item_codes,
                    )
                    if domain.code == "TRAINING":
                        # Explicit, authorized sync point (task: "assegnano o
                        # modificano il ruolo TRAINING di un account già
                        # collegato") — same transaction as the access change
                        # itself, committed together below.
                        training_integration.sync_training_role_if_linked(db, account.id, role_code)
            except ValueError as exc:
                db.rollback()
                flash(f"Nothing saved. {exc}", "error")
                status = 400
                submitted = request.form
            else:
                db.commit()
                flash("Domain access updated.", "info")
                return redirect(profile_return)

        access_by_code = {row.domain_code: row for row in account_service.list_direct_domain_access_for_account(db, account.id)}
        items_by_code = account_service.list_direct_domain_item_access_for_account(db, account.id)
        domains_view = []
        for d in DOMAINS:
            access = access_by_code.get(d.code)
            if access is None or not access.enabled:
                mode = _ACCESS_NONE
            elif access.scope == m.DOMAIN_ACCESS_SCOPE_SELECTED and d.items:
                mode = _ACCESS_SELECTED
            else:
                mode = _ACCESS_ALL
            if submitted is not None:
                legacy = _ACCESS_ALL if submitted.get(f'enabled_{d.code}') == 'on' else _ACCESS_NONE
                mode = submitted.get(f'access_{d.code}', legacy)
                access = {'role_code': submitted.get(f'role_{d.code}', '')}
                items_by_code[d.code] = set(submitted.getlist(f'items_{d.code}'))
            domains_view.append({
                "domain": d, "access": access, "mode": mode,
                "selected_items": items_by_code.get(d.code, set()) if mode == _ACCESS_SELECTED else set(),
            })
        return render_template("admin_account_access.html", account=account, domains_view=domains_view,profile_return=profile_return,profile_person=profile_person), status


# The three access choices of the Access screen (ACCOUNT_ITEM_ACCESS_001).
_ACCESS_NONE = "none"
_ACCESS_ALL = "all"
_ACCESS_SELECTED = "selected"


# ---------------------------------------------------------------------------
# Admin — Legal Entities (standalone, separate from Compensation — task:
# "La gestione Legal Entity resta separata da Compensation e richiamabile
# in futuro dalle impostazioni del dominio"). Compensation only ever reads
# these rows (`legal_entity_service.list_legal_entities`/`get_legal_entity`
# — see `compensation_routes.py`); this is the one place they are created
# or edited.
# ---------------------------------------------------------------------------


@app.route("/admin/legal-entities")
@require_admin
def admin_legal_entities():
    with SessionFactory() as db:
        entities = legal_entity_service.list_legal_entities(db)
        return render_template("admin_legal_entities.html", entities=entities)


@app.route("/admin/legal-entities/new", methods=["GET", "POST"])
@require_admin
def admin_legal_entity_new():
    if request.method == "POST":
        require_csrf()
        legal_name = request.form.get("legal_name", "").strip()
        status = request.form.get("status") or "ACTIVE"

        with SessionFactory() as db:
            try:
                legal_entity_service.create_legal_entity(db, legal_name=legal_name, status=status)
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return render_template("admin_legal_entity_form.html", mode="create", entity=None), 400

        flash(f"Legal Entity {legal_name!r} created.", "info")
        return redirect(url_for("admin_legal_entities"))

    return render_template("admin_legal_entity_form.html", mode="create", entity=None)


@app.route("/admin/legal-entities/<int:entity_id>/edit", methods=["GET", "POST"])
@require_admin
def admin_legal_entity_edit(entity_id: int):
    with SessionFactory() as db:
        entity = legal_entity_service.get_legal_entity(db, entity_id)
        if entity is None:
            abort(404)

        if request.method == "POST":
            require_csrf()
            legal_name = request.form.get("legal_name", "").strip()
            status = request.form.get("status") or "ACTIVE"
            try:
                legal_entity_service.update_legal_entity(db, entity, legal_name=legal_name, status=status)
                db.commit()
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")
                return render_template("admin_legal_entity_form.html", mode="edit", entity=entity), 400

            flash("Legal Entity updated.", "info")
            return redirect(url_for("admin_legal_entities"))

        return render_template("admin_legal_entity_form.html", mode="edit", entity=entity)


# ---------------------------------------------------------------------------
# Admin — linking an RF-One account to a Training identity
# ---------------------------------------------------------------------------


@app.route("/admin/accounts/<int:account_id>/training-link", methods=["GET", "POST"])
@require_admin
def admin_account_training_link(account_id: int):
    with SessionFactory() as db:
        account = account_service.get_account(db, account_id)
        if account is None:
            abort(404)
        from registry_navigation import account_return
        profile_person, profile_return = account_return(db, account)
        existing_link = training_integration.get_link_for_rfone_account(db, account_id)

        if request.method == "POST":
            require_csrf()
            action = request.form.get("action")
            try:
                if action == "link_existing":
                    training_account_id = request.form.get("training_account_id", type=int)
                    if not training_account_id:
                        raise ValueError("Select a Training identity to link.")
                    training_integration.link_existing_training_account(
                        db, rfone_account_id=account_id, training_account_id=training_account_id,
                    )
                elif action == "create_new":
                    role_code = request.form.get("role_code", "")
                    training_integration.create_and_link_training_identity(
                        db, rfone_account_id=account_id, role_code=role_code,
                    )
                else:
                    raise ValueError("Unknown action.")
                db.commit()
            except (ValueError, training_integration.AlreadyLinkedError) as exc:
                db.rollback()
                flash(str(exc), "error")
                return render_template("admin_account_training_link.html", account=account, existing_link=existing_link, linked_training_account=None, unlinked_accounts=training_integration.list_unlinked_training_accounts(db), profile_person=profile_person, profile_return=profile_return), 400

            flash("Training identity linked.", "info")
            return redirect(profile_return)

        unlinked_accounts = training_integration.list_unlinked_training_accounts(db) if existing_link is None else []
        linked_training_account = (
            db.get(m.TrainingAccount, existing_link.training_account_id) if existing_link is not None else None
        )
        return render_template(
            "admin_account_training_link.html", account=account, existing_link=existing_link,
            linked_training_account=linked_training_account, unlinked_accounts=unlinked_accounts,
            profile_person=profile_person, profile_return=profile_return,
        )


# ---------------------------------------------------------------------------
# Trainer-facing — creating a brand-new student directly usable with the
# RF-One login (task §4). Independent of RF-One admin status: gated on
# "currently has the Training trainer role", never on `is_admin`.
# ---------------------------------------------------------------------------


@app.route("/training-trainer/students/new", methods=["GET", "POST"])
@training_integration.require_training_trainer(auth, SessionFactory)
def training_trainer_new_student():
    return redirect("/training/manage/students")

    if request.method == "POST":
        require_csrf()
        username = request.form.get("username", "").strip()
        display_name = request.form.get("display_name", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        password_confirm = request.form.get("password_confirm", "")

        if password != password_confirm:
            flash("Passwords did not match.", "error")
            return render_template("training_trainer_new_student.html"), 400
        if not email:
            flash("Email is required for a new student.", "error")
            return render_template("training_trainer_new_student.html"), 400

        with SessionFactory() as db:
            try:
                rfone_account, _training_account = training_integration.create_student_via_rf_one(
                    db, username=username, display_name=display_name, password=password, email=email,
                )
                db.commit()
            except (training_integration.StudentCreationError, account_service.EmailTakenError, ValueError) as exc:
                db.rollback()
                flash(str(exc), "error")
                return render_template("training_trainer_new_student.html"), 400

            try:
                _issue_and_send_code(
                    db, account=rfone_account, purpose=recovery_service.PURPOSE_EMAIL_VERIFICATION,
                    target_email=rfone_account.email, subject=_VERIFICATION_EMAIL_SUBJECT,
                    body_template=_VERIFICATION_EMAIL_BODY,
                )
            except recovery_service.RateLimitedError:
                pass  # cannot happen for a brand-new account's first code; defensive only

        flash(f"Student {display_name!r} created — they can now log in to RF-One directly.", "info")
        return redirect(url_for("home"))

    return render_template("training_trainer_new_student.html")


@app.route("/training-trainer/students")
@training_integration.require_training_trainer(auth, SessionFactory)
def training_trainer_students():
    with SessionFactory() as db:
        students = training_integration.list_training_students(db)
        return render_template("training_trainer_students.html", students=students)


@app.route("/training-trainer/students/<int:account_id>/reset-password", methods=["POST"])
@training_integration.require_training_trainer(auth, SessionFactory)
def training_trainer_reset_student_password(account_id: int):
    require_csrf()
    password = request.form.get("password", "")
    password_confirm = request.form.get("password_confirm", "")

    with SessionFactory() as db:
        student = account_service.get_account(db, account_id)
        if student is None or not training_integration.is_pure_training_student(db, student):
            abort(404)
        if password != password_confirm:
            flash("Passwords did not match.", "error")
        else:
            try:
                account_service.set_password(db, student, password)
                db.commit()
                flash("Student password updated.", "info")
            except ValueError as exc:
                db.rollback()
                flash(str(exc), "error")

    return redirect(url_for("training_trainer_students"))


# ---------------------------------------------------------------------------
# Profile — email on file, verification, and change (task §1). The ONE
# general mechanism every RF-One-login Domain shares; never a per-Domain
# profile/recovery. Login itself is never gated on email/verification
# status (task: "mantieni funzionante il login attuale") — only the
# self-service recovery flow below is.
# ---------------------------------------------------------------------------


@app.route("/profile")
@require_login
def profile():
    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None:
            log_out()
            return redirect(url_for("login"))
        pending = recovery_service.get_pending_code(db, account.id, recovery_service.PURPOSE_EMAIL_VERIFICATION)
        from rfone_data_store.employee_directory import context_person_id
        person_id = context_person_id(db, "RFONE_ACCOUNT", account.id)
        reference_person = db.get(m.Employee, person_id) if person_id is not None else None
        return render_template(
            "profile.html", account=account, reference_person=reference_person,
            pending_email=pending.target_email if pending is not None else None,
        )


@app.route("/profile/email", methods=["POST"])
@require_login
def profile_email():
    require_csrf()
    current_password = request.form.get("current_password", "")
    new_email_raw = request.form.get("email", "")

    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None:
            log_out()
            return redirect(url_for("login"))

        if not account_service.verify_password(account, current_password):
            flash("Current password is incorrect.", "error")
            return redirect(url_for("profile"))

        try:
            new_email = account_service.normalize_email(new_email_raw)
            if not new_email or "@" not in new_email:
                raise ValueError("A valid email address is required.")
            if account.email == new_email:
                raise ValueError("This is already your current email.")
            account_service.check_email_available(db, new_email, exclude_account_id=account.id)
        except (ValueError, account_service.EmailTakenError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("profile"))

        # Case A (no email on file yet): record it now, unverified, so the
        # profile shows "on file, pending confirmation" immediately. Case B
        # (changing an existing, verified email): deliberately do NOT touch
        # `account.email` here — it stays the old, verified address until
        # the code below is confirmed (task: "Mantieni il vecchio indirizzo
        # verificato fino al completamento"); the new address lives only in
        # the code row's `target_email` until then.
        if account.email is None:
            account_service.request_account_email(db, account, new_email)
            db.commit()

        try:
            _issue_and_send_code(
                db, account=account, purpose=recovery_service.PURPOSE_EMAIL_VERIFICATION,
                target_email=new_email, subject=_VERIFICATION_EMAIL_SUBJECT,
                body_template=_VERIFICATION_EMAIL_BODY,
            )
        except recovery_service.RateLimitedError:
            flash("Please wait a minute before requesting another code.", "error")
            return redirect(url_for("profile"))

    flash(f"A verification code has been sent to {new_email}.", "info")
    return redirect(url_for("profile"))


@app.route("/profile/email/resend", methods=["POST"])
@require_login
def profile_email_resend():
    require_csrf()
    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None:
            log_out()
            return redirect(url_for("login"))

        pending = recovery_service.get_pending_code(db, account.id, recovery_service.PURPOSE_EMAIL_VERIFICATION)
        if pending is None:
            flash("There is no pending email verification to resend.", "error")
            return redirect(url_for("profile"))

        try:
            _issue_and_send_code(
                db, account=account, purpose=recovery_service.PURPOSE_EMAIL_VERIFICATION,
                target_email=pending.target_email, subject=_VERIFICATION_EMAIL_SUBJECT,
                body_template=_VERIFICATION_EMAIL_BODY,
            )
        except recovery_service.RateLimitedError:
            flash("Please wait a minute before requesting another code.", "error")
            return redirect(url_for("profile"))

    flash("A new verification code has been sent.", "info")
    return redirect(url_for("profile"))


@app.route("/profile/email/verify", methods=["POST"])
@require_login
def profile_email_verify():
    require_csrf()
    submitted_code = request.form.get("code", "")

    with SessionFactory() as db:
        account = load_current_account(db)
        if account is None:
            log_out()
            return redirect(url_for("login"))

        pending = recovery_service.get_pending_code(db, account.id, recovery_service.PURPOSE_EMAIL_VERIFICATION)
        if pending is None:
            flash("There is no pending verification code — request a new one.", "error")
            return redirect(url_for("profile"))
        target_email = pending.target_email

        result = recovery_service.verify_and_consume_code(
            db, account_id=account.id, purpose=recovery_service.PURPOSE_EMAIL_VERIFICATION,
            submitted_code=submitted_code, flask_secret_key=app.secret_key,
        )
        if not result.ok:
            db.commit()  # persists the attempt (attempts_used/invalidated_at) even on failure
            flash("Invalid or expired code.", "error")
            return redirect(url_for("profile"))

        account_service.confirm_account_email(db, account, target_email)
        recovery_service.invalidate_pending_codes(db, account.id, exclude_id=result.code_row.id)
        db.commit()

    flash("Email verified.", "info")
    return redirect(url_for("profile"))


# ---------------------------------------------------------------------------
# Forgot password — self-service recovery (task §2). The exact same
# response is shown for every ineligible case (unknown username, email
# mismatch, unverified email, inactive account) — never a distinct message
# per case (task: "non rivelare esistenza, stato o email dell'account").
# ---------------------------------------------------------------------------

_FORGOT_PASSWORD_GENERIC_MESSAGE = "If the details match an eligible account, you will receive a verification code."


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        require_csrf()
        # One box: the username OR the verified email (18 Nov 2026). The code only ever goes to the
        # account's own verified email, so knowing the email or the username is enough to ask for it.
        identifier = request.form.get("username", "").strip()
        normalized_username = identifier.lower()

        with SessionFactory() as db:
            if "@" in identifier:
                matches = list(db.scalars(select(m.RFOneAccount).where(
                    m.RFOneAccount.email == account_service.normalize_email(identifier),
                    m.RFOneAccount.status == "ACTIVE", m.RFOneAccount.email_verified_at.is_not(None)).limit(2)))
                # an email shared by two accounts is ambiguous: nobody gets a code, same answer
                account = matches[0] if len(matches) == 1 else None
                if account is not None:
                    normalized_username = account.username
            else:
                account = account_service.get_account_by_username(db, normalized_username)
            eligible = (
                account is not None
                and account.status == "ACTIVE"
                and account.email_verified_at is not None
            )
            if eligible:
                try:
                    _issue_and_send_code(
                        db, account=account, purpose=recovery_service.PURPOSE_PASSWORD_RESET,
                        target_email=account.email, subject=_PASSWORD_RESET_EMAIL_SUBJECT,
                        body_template=_PASSWORD_RESET_EMAIL_BODY,
                    )
                except recovery_service.RateLimitedError:
                    pass  # same generic response either way — a rate limit is never revealed either

        # Stored regardless of eligibility — its mere presence proves
        # nothing (it is just "which username step 2 should check a
        # submitted code against"), and step 2 gives the identical generic
        # error for a real-but-wrong code and a nonexistent/ineligible
        # account alike.
        auth.set_pending_password_reset_username(normalized_username)
        flash(_FORGOT_PASSWORD_GENERIC_MESSAGE, "info")
        return redirect(url_for("forgot_password_code"))

    return render_template("forgot_password.html")


@app.route("/forgot-password/code", methods=["GET", "POST"])
def forgot_password_code():
    pending_username = auth.get_pending_password_reset_username()
    if not pending_username:
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        require_csrf()
        submitted_code = request.form.get("code", "")
        new_password = request.form.get("new_password", "")
        new_password_confirm = request.form.get("new_password_confirm", "")

        if not new_password or new_password != new_password_confirm:
            flash("Passwords did not match.", "error")
            return render_template("forgot_password_code.html"), 400

        with SessionFactory() as db:
            account = account_service.get_account_by_username(db, pending_username)
            if account is None:
                flash("Invalid or expired code.", "error")
                return render_template("forgot_password_code.html"), 400

            result = recovery_service.verify_and_consume_code(
                db, account_id=account.id, purpose=recovery_service.PURPOSE_PASSWORD_RESET,
                submitted_code=submitted_code, flask_secret_key=app.secret_key,
            )
            if not result.ok:
                db.commit()  # persists the attempt even on failure
                flash("Invalid or expired code.", "error")
                return render_template("forgot_password_code.html"), 400

            account_service.set_password(db, account, new_password)
            recovery_service.invalidate_pending_codes(db, account.id)
            db.commit()

            try:
                ses_email.send_email(
                    to_address=account.email, from_address=EMAIL_FROM_ADDRESS, region_name=AWS_REGION,
                    subject=_PASSWORD_CHANGED_EMAIL_SUBJECT,
                    text_body=_PASSWORD_CHANGED_EMAIL_BODY.format(username=account.username),
                )
            except ses_email.EmailSendError:
                pass

        auth.clear_pending_password_reset_username()
        flash("Your password has been reset. Please log in with your new password.", "info")
        return redirect(url_for("login"))

    return render_template("forgot_password_code.html")


# Additive TEST feature; keep existing authentication and directory access.
register_interview_routes(app, SessionFactory=SessionFactory, require_login=require_login,
    require_admin=require_admin, require_csrf=require_csrf, require_domain_access=require_domain_access)


from forgot_username_routes import register_forgot_username_routes  # noqa: E402
register_forgot_username_routes(app, SessionFactory=SessionFactory, require_csrf=require_csrf, m=m,
    account_service=account_service, send_email=ses_email.send_email,
    from_address=EMAIL_FROM_ADDRESS, region_name=AWS_REGION)
from role_profile_routes import register_role_profile_routes
register_role_profile_routes(app, SessionFactory=SessionFactory, require_admin=require_admin,
    load_current_account=load_current_account, require_csrf=require_csrf, domains=DOMAINS)


# Shared login must never expose modules while a new student awaits activation.
@app.before_request
def pending_training_activation_gate():
    from training_activation_guard import reject_pending_session
    return reject_pending_session(app, SessionFactory, auth)



# RF-One Control Center: Owner-only, read-only project oversight.
from control_center_routes import register_control_center_routes
register_control_center_routes(
    app, require_login=require_login, SessionFactory=SessionFactory,
    load_current_account=load_current_account, require_csrf=require_csrf,
)

from myrf_schedule_panel import register_myrf_schedule_panel
register_myrf_schedule_panel(app, session_factory=SessionFactory, require_login=require_login, load_current_account=load_current_account, require_csrf=require_csrf)

# Legal Entity dossier: existing administrator permissions and CSRF only.
# Idempotent activation also permits an overlay of an existing production
# image without replacing unrelated deployed modules.
from legal_entity_admin_routes import activate_legal_entity_dossier
activate_legal_entity_dossier(
    app, SessionFactory=SessionFactory, require_admin=require_admin,
    require_csrf=require_csrf,
)

# RF-One Shift: authenticated FOH/BOH planner (no staging invite routes).
from rf_shift import register_production as register_shift_production
from auth import require_login as shift_require_login, load_current_account as shift_current_account
register_shift_production(
    app, SessionFactory=SessionFactory,
    require_login=shift_require_login,
    load_current_account=shift_current_account,
)

# Canonical Security System. Registration is read-only at startup;
# its three PostgreSQL tables are initialized in a separate migration task.
from security_system import attach2 as attach_security_system
attach_security_system(app, SessionFactory, auth)
