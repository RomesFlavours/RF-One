"""RF-One Web ↔ Training single-login integration.

Mounts Training's EXISTING blueprint (`03 Software/Training/routes.py`)
onto this application unchanged — zero modifications to any Training file
— and adds the one thing Training's own code cannot know about itself:
that a request already carries a trusted RF-One identity, so Training must
never show its own login form for it.

How single sign-on works here (no second login):
  1. `install_training_blueprint()` loads Training's `routes.py` (and, via
     its own imports, `auth.py`/`db.py`/`dish_data.py`) from a brand-new
     module namespace, so it never collides with this application's OWN
     `auth`/`db` modules of the same plain names — Training's routes.py
     does `from auth import ...`/`from db import ...` and must resolve
     those to ITS OWN files, not this app's. Training's routes/decorators
     are otherwise used exactly as-is.
  2. `enforce_training_sso()`, called from an `app.before_request` hook
     scoped to the `training` blueprint, re-verifies on EVERY request
     (never cached in the session) that the CURRENT RF-One session belongs
     to an ACTIVE `RFOneAccount` with an enabled `TRAINING`
     `RFOneAccountDomainAccess` row and a valid `role_code`
     ('trainer'/'student' — the exact values Training's own
     `TrainingAccount.role` check constraint already accepts, so this is
     never a second, independently-maintained role vocabulary). Only then
     does it write Training's OWN session key
     (`training_account_id`, matching `Training/auth.py`'s
     `SESSION_ACCOUNT_KEY` exactly) — never by calling Training's `log_in()`
     (which clears the WHOLE shared session, including RF-One's own key).
     If anything is missing or invalid, any stray Training session key is
     removed and the request is redirected — a leftover/tampered Training
     session can never substitute for a real RF-One login.
  3. Because RF-One Web's own `/logout` clears the entire Flask session
     (`auth.log_out()` -> `flask_session.clear()`), it removes Training's
     session key too, for free — logging out of RF-One always logs out of
     Training in the same request.

Registry effective permissions are authoritative in the current company.
The Training identity and its history remain domain-owned. A request-only
role view applies the current effective role without rewriting stored
Training identity data during navigation.
"""

from __future__ import annotations

import importlib
import os
import secrets
import sys

from dataclasses import dataclass
from functools import wraps

from flask import abort, flash, redirect, request, session as flask_session, url_for

from rfone_data_store import models as m
from rfone_data_store import rfone_account_service as account_service
from rfone_data_store.training import service as training_service

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_TRAINING_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "Training"))

TRAINING_DOMAIN_CODE = "TRAINING"
# Must match Training/auth.py's own SESSION_ACCOUNT_KEY exactly — this is
# the ONE shared contract this integration relies on with Training's
# unmodified code.
TRAINING_SESSION_ACCOUNT_KEY = "training_account_id"
VALID_TRAINING_ROLE_CODES = ("trainer", "student")


def effective_training_role(role_code: str | None) -> str | None:
    """ADMIN_PERMISSIONS_001 — the Training role a TRAINING `role_code`
    grants. The Domain administrator role (`admin`, any case) is Training's
    administrator, i.e. 'trainer' (the only editing role Training's own
    `TrainingAccount.role` knows). 'trainer'/'student' map to themselves;
    anything else grants no Training role. Never creates or links a
    Training identity by itself."""
    normalized = account_service.normalize_role_code(role_code)
    if normalized == account_service.DOMAIN_ADMIN_ROLE:
        return "trainer"
    return normalized if normalized in VALID_TRAINING_ROLE_CODES else None


def install_training_blueprint():
    """Loads Training's `routes.py` (hence its `auth`/`db`/`dish_data`)
    into fresh, uniquely-named modules so its internal
    `from auth import ...` / `from db import ...` resolve to ITS OWN files
    even though this application already has its own `auth`/`db` modules
    loaded under those exact plain names. Returns Training's unmodified
    `training_bp` Blueprint, ready to register.

    Training's view functions bind `auth.require_login`, `db.SessionFactory`
    etc. as plain names AT IMPORT TIME (`from auth import require_login`),
    so once this function returns, nothing later needs to keep juggling
    `sys.modules` — the blueprint's routes already hold direct references
    to the correct function/session-factory objects."""

    if _TRAINING_DIR not in sys.path:
        sys.path.insert(0, _TRAINING_DIR)

    # Save whatever this application's OWN 'auth'/'db' modules currently
    # occupy in sys.modules, so Training's fresh imports of those same
    # plain names don't see them (and so we can restore them afterward for
    # anything else that later does `import auth`/`import db` expecting
    # THIS app's own).
    saved_modules = {
        name: sys.modules.pop(name, None) for name in ("auth", "db", "dish_data", "routes")
    }

    try:
        training_routes_module = importlib.import_module("routes")
        training_bp = training_routes_module.training_bp
    finally:
        # Rename Training's freshly-loaded modules out of the generic
        # names so they don't linger there, then restore this
        # application's own.
        for name in ("auth", "db", "dish_data", "routes"):
            loaded = sys.modules.pop(name, None)
            if loaded is not None:
                sys.modules[f"_training_internal_{name}"] = loaded
        for name, previous in saved_modules.items():
            if previous is not None:
                sys.modules[name] = previous
        if _TRAINING_DIR in sys.path:
            sys.path.remove(_TRAINING_DIR)

    return training_bp


@dataclass(frozen=True)
class TrainingAuthorizationResult:
    training_account: "m.TrainingAccount | None"
    error: str | None
    role_mismatch: bool = False


def check_training_authorization(session, rfone_account: "m.RFOneAccount") -> TrainingAuthorizationResult:
    """Read-only, per-request Registry authorization with a linked domain identity.

    The role can differ across companies; a stored Training role cannot
    replace the effective Registry role or preserve a revoked privilege.
    """

    access_rows = account_service.list_domain_access_for_account(session, rfone_account.id)
    access = next((r for r in access_rows if r.domain_code == TRAINING_DOMAIN_CODE), None)
    if access is None or not access.enabled:
        return TrainingAuthorizationResult(None, "Your RF-One account has no Training access.")

    role_code = effective_training_role(access.role_code)
    if role_code is None:
        return TrainingAuthorizationResult(
            None, "Your Training access has no valid role. Contact an administrator.",
        )

    link = session.query(m.RFOneTrainingIdentityLink).filter(
        m.RFOneTrainingIdentityLink.rfone_account_id == rfone_account.id
    ).first()
    if link is None:
        return TrainingAuthorizationResult(
            None, "Your account has no linked Training identity. Contact an administrator.",
        )

    training_account = session.get(m.TrainingAccount, link.training_account_id)
    if training_account is None:
        return TrainingAuthorizationResult(
            None, "The linked Training identity is no longer valid. Contact an administrator.",
        )

    from rfone_data_store.training.workspace import TrainingStudentProfile
    profile = session.get(TrainingStudentProfile, training_account.id)
    if profile and profile.archived_at:
        return TrainingAuthorizationResult(None, 'Student archived. Training access is unavailable.')

    from rfone_data_store.web_access import AuthorizedTrainingAccount
    return TrainingAuthorizationResult(AuthorizedTrainingAccount(training_account, role_code), None)


def _role_mismatch_response(message: str):
    """A direct 403 body — never a redirect, so an incoherent-role account
    can never be caught in a redirect loop (task §3)."""
    return f"<h1>403 Forbidden</h1><p>{message}</p>", 403


def enforce_training_sso(app_auth_module, session_factory) -> "object | None":
    """Call from `app.before_request`. Returns a Flask response to
    short-circuit the request (redirect or 403), or `None` to let it
    proceed with `flask.session[TRAINING_SESSION_ACCOUNT_KEY]` already set
    correctly. Purely a read-only check — see
    `check_training_authorization`."""

    if request.blueprint != "training":
        return None

    with session_factory() as db:
        account = app_auth_module.load_current_account(db)
        if account is None or account.status != "ACTIVE":
            flask_session.pop(TRAINING_SESSION_ACCOUNT_KEY, None)
            flash("Sign in to RF-One to continue.", "error")
            return redirect(url_for("login", next=request.path))

        result = check_training_authorization(db, account)

        if result.role_mismatch:
            flask_session.pop(TRAINING_SESSION_ACCOUNT_KEY, None)
            return _role_mismatch_response(result.error)

        if result.training_account is None:
            flask_session.pop(TRAINING_SESSION_ACCOUNT_KEY, None)
            flash(result.error, "error")
            return redirect(url_for("home"))

        from flask import g
        g.rfone_training_account = result.training_account
        flask_session[TRAINING_SESSION_ACCOUNT_KEY] = result.training_account.id

    return None


def require_training_trainer(app_auth_module, session_factory):
    """Decorator factory for RF-One Web's OWN routes (not Training's) that
    need "this account currently has the Training trainer role" — e.g. the
    RF-One-side student-creation flow. Deliberately independent of
    `auth.require_admin` (task: "Essere amministratore RF-One NON assegna
    automaticamente accesso o ruolo addestratore in Training"). Read-only,
    same as `enforce_training_sso` — see `check_training_authorization`."""

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if app_auth_module.current_account_id() is None:
                return redirect(url_for("login", next=request.path))
            with session_factory() as db:
                account = app_auth_module.load_current_account(db)
                if account is None or account.status != "ACTIVE":
                    app_auth_module.log_out()
                    return redirect(url_for("login", next=request.path))
                result = check_training_authorization(db, account)
                if result.role_mismatch:
                    flask_session.pop(TRAINING_SESSION_ACCOUNT_KEY, None)
                    return _role_mismatch_response(result.error)
                if result.training_account is None or result.training_account.role != "trainer":
                    abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


# ---------------------------------------------------------------------------
# Admin: linking an existing Training identity, or creating a new one
# ---------------------------------------------------------------------------


def get_link_for_rfone_account(session, rfone_account_id: int) -> "m.RFOneTrainingIdentityLink | None":
    return session.query(m.RFOneTrainingIdentityLink).filter(
        m.RFOneTrainingIdentityLink.rfone_account_id == rfone_account_id
    ).first()


def list_unlinked_training_accounts(session) -> list["m.TrainingAccount"]:
    """Existing `TrainingAccount` rows not yet linked to any `RFOneAccount`
    — the explicit selection list an admin picks from (task: "impedendo
    collegamenti duplicati o sostituzioni silenziose")."""
    linked_ids = {
        row.training_account_id
        for row in session.query(m.RFOneTrainingIdentityLink.training_account_id).all()
    }
    # Training's own service module only exposes list_all_students() (no
    # trainer-listing helper), so this reads the model directly — read-only,
    # no new Training behavior introduced.
    accounts = session.query(m.TrainingAccount).order_by(m.TrainingAccount.username).all()
    return [a for a in accounts if a.id not in linked_ids]


class AlreadyLinkedError(ValueError):
    pass


def sync_training_role_if_linked(session, rfone_account_id: int, role_code: str | None) -> None:
    """The ONLY place `TrainingAccount.role` is written outside account/
    identity creation — call exclusively from an explicit, authorized POST
    that assigns/changes an already-linked account's TRAINING `role_code`
    (task §2, first bullet). Does nothing (no error, no write) if the
    account has no linked `TrainingAccount` yet — never creates one as a
    side effect — and does nothing for an invalid/missing `role_code`.
    Runs unconditionally whenever called with a valid `role_code`, even if
    it equals the value already stored (task §4: fixing a pre-existing
    incoherence must not depend on the RF-One value actually changing)."""
    role_code = effective_training_role(role_code)
    if role_code is None:
        return
    link = get_link_for_rfone_account(session, rfone_account_id)
    if link is None:
        return
    training_account = session.get(m.TrainingAccount, link.training_account_id)
    if training_account is not None:
        training_account.role = role_code
        session.flush()


def link_existing_training_account(session, *, rfone_account_id: int, training_account_id: int, sync_role=True) -> "m.RFOneTrainingIdentityLink":
    """Explicit admin action — never automatic, never by matching
    display_name/username. If the RF-One account already has a valid
    TRAINING `role_code` at link time, syncs the newly-linked
    `TrainingAccount.role` to match, in the SAME flush/transaction (task
    §2, second bullet) — never touches any OTHER, unlinked account."""
    if get_link_for_rfone_account(session, rfone_account_id) is not None:
        raise AlreadyLinkedError("This RF-One account already has a linked Training identity.")
    existing_for_training = session.query(m.RFOneTrainingIdentityLink).filter(
        m.RFOneTrainingIdentityLink.training_account_id == training_account_id
    ).first()
    if existing_for_training is not None:
        raise AlreadyLinkedError("This Training identity is already linked to another RF-One account.")

    link = m.RFOneTrainingIdentityLink(rfone_account_id=rfone_account_id, training_account_id=training_account_id)
    session.add(link)

    access_rows = account_service.list_domain_access_for_account(session, rfone_account_id)
    training_access = next((r for r in access_rows if r.domain_code == TRAINING_DOMAIN_CODE), None)
    training_role = effective_training_role(training_access.role_code) if training_access is not None else None
    if sync_role and training_role is not None:
        training_account = session.get(m.TrainingAccount, training_account_id)
        training_account.role = training_role

    session.flush()
    return link


def create_and_link_training_identity(
    session, *, rfone_account_id: int, role_code: str,
) -> "m.RFOneTrainingIdentityLink":
    """The "enablement" flow (task §2): for an `RFOneAccount` with no
    Training identity yet, creates one — WITHOUT a second password. The
    `TrainingAccount.password_hash` column is structurally required
    (existing, FROZEN schema) but is never used for authentication in this
    integration (Training is only ever entered via RF-One SSO here), so a
    random, unknown, immediately-discarded value satisfies it."""
    if effective_training_role(role_code) is None:
        raise ValueError(f"Invalid role_code {role_code!r} — must be one of {VALID_TRAINING_ROLE_CODES}")
    role_code = effective_training_role(role_code)
    if get_link_for_rfone_account(session, rfone_account_id) is not None:
        raise AlreadyLinkedError("This RF-One account already has a linked Training identity.")

    rfone_account = session.get(m.RFOneAccount, rfone_account_id)
    if rfone_account is None:
        raise ValueError("RFOneAccount not found")

    training_account = training_service.create_account(
        session, display_name=rfone_account.display_name, username=rfone_account.username,
        password=secrets.token_urlsafe(32), role=role_code,
    )
    link = m.RFOneTrainingIdentityLink(rfone_account_id=rfone_account_id, training_account_id=training_account.id)
    session.add(link)
    session.flush()
    return link


# ---------------------------------------------------------------------------
# Trainer-facing: creating a brand-new student from within RF-One Web
# ---------------------------------------------------------------------------


class StudentCreationError(ValueError):
    pass


def is_pure_training_student(session, rfone_account: "m.RFOneAccount") -> bool:
    """True only for an RF-One account that is NOT an admin and has NO
    Domain access other than an enabled TRAINING/'student' row — the exact
    population a Training trainer may reset the RF-One password of (task:
    "Non consentire all'addestratore di resettare credenziali di
    amministratori o account con privilegi in altri Domain")."""
    if rfone_account.is_admin:
        return False
    from rfone_data_store import access_profiles as profiles
    companies = profiles.company_ids_for_account(session, rfone_account.id) | {None}
    grants = [value for company in companies for value in
              profiles.effective_permissions(session, rfone_account.id, company_id=company).items()]
    return bool(grants) and all(code == TRAINING_DOMAIN_CODE and
                               effective_training_role(value['role_code']) == 'student'
                               for code, value in grants)


def list_training_students(session) -> list["m.RFOneAccount"]:
    """All RF-One accounts a Training trainer may see/manage in this
    integration — pure Training students only (see
    `is_pure_training_student`)."""
    candidates = session.query(m.RFOneAccount).filter(
        m.RFOneAccount.status == "ACTIVE"
    ).order_by(m.RFOneAccount.display_name).all()
    return [a for a in candidates if is_pure_training_student(session, a)]


def dismissed_invitation_stub(db, card):
    """Identify an inert duplicate for exclusion only. Never activate or modify this login."""
    import re
    from sqlalchemy import select
    from rfone_data_store import access_profiles as profiles, hire_flow as hf, people_registry as people

    if not card or card.active is not False:
        return None
    original = hf.placeholder_login(db, card.id)
    if original:
        return original
    # Registry dismissal invalidates every non-owner session, including never-used stubs.
    # Account activation elsewhere still requires the original version 1 invariant.
    linked = list(db.scalars(select(m.RFOneAccount).join(m.EmployeeContextLink,
        m.EmployeeContextLink.rfone_account_id == m.RFOneAccount.id).where(
        m.EmployeeContextLink.employee_id == card.id)))
    if len(linked) != 1:
        return None
    login = linked[0]
    if (login.session_version != 2 or login.status != 'INACTIVE' or login.password_hash != '!'
            or not re.fullmatch(r'employee-[0-9a-f]{32}', login.username)
            or login.is_admin or login.is_owner or login.email or login.email_verified_at
            or profiles.has_additional_role_access(db, card.id, login.id)):
        return None
    events = list(db.scalars(select(m.EmployeeDirectoryEvent.details).where(
        m.EmployeeDirectoryEvent.employee_id == card.id, m.EmployeeDirectoryEvent.action == 'DISMISSED')))
    if len(events) != 1 or (events[0] or {}).get('reason') != 'MANUAL_RF1':
        return None
    for column in (m.RFOneAccountDomainAccess.account_id, m.RFOneAccountDomainItemAccess.account_id,
                   m.RFOneTrainingIdentityLink.rfone_account_id, people.PersonAccountLink.account_id):
        if db.scalar(select(column).where(column == login.id).limit(1)) is not None:
            return None
    return login


def create_student_via_rf_one(
    session, *, username: str, display_name: str, password: str, email: str,
    confirmation: str | None = None, placeholder: "m.RFOneAccount | None" = None,
    reviewed_stub_id: int | None = None,
) -> tuple["m.RFOneAccount", "m.TrainingAccount"]:
    """One transaction over Registry, qualification, login and existing Training data.

    Caller commits and then sends the invitation. Existing credentials and grants
    are never overwritten; uncertain matches require explicit human confirmation.
    """
    from sqlalchemy import select
    from rfone_data_store import student_registry as registry
    from rfone_data_store.training import workspace as ws
    if not display_name.strip() or len(display_name.strip()) > 255 or not username.strip() or len(username.strip()) > 64:
        raise StudentCreationError('Enter a valid name and username.')
    email = account_service._validate_email_format(email)
    if reviewed_stub_id is not None:
        from rfone_data_store import hire_flow as hf, people_registry as people
        people.lock_identity_evidence(session, display_name, email, username)
        old_id = hf.card_for_account(session, reviewed_stub_id)
        old = session.get(m.Employee, old_id, with_for_update=True) if old_id else None
        stub = dismissed_invitation_stub(session, old)
        matches = {row['key'] for row in registry.candidates(session, display_name, email, username)}
        if (not old or old.active is not False or not stub or stub.id != reviewed_stub_id
                or not placeholder or placeholder.id == stub.id
                or confirmation != f'dismissed:{old_id}:{stub.id}'
                or matches - {f'account:{placeholder.id}'} != {f'account:{stub.id}'}):
            raise StudentCreationError('Registry changed. Review the active card again.')
        person = people.create_identity(session, full_name=display_name.strip(), email=email,
            normalized_name=' '.join(display_name.casefold().split()))
        rfone_account = None
    else:
        person, rfone_account = registry.resolve(session, name=display_name, email=email,
            username=username, confirmation=confirmation, placeholder_id=placeholder.id if placeholder else None)
    if placeholder is not None and rfone_account is not None:
        raise StudentCreationError('This person has two RF-One logins to review: one on the Registry card and one on the match you confirmed. Nothing was created.')
    new_account = rfone_account is None
    if new_account and placeholder is not None:
        # The card's own never-used login becomes this student's login: one person, one login.
        rfone_account = placeholder
        account_service.check_email_available(session, email, exclude_account_id=placeholder.id)
        rfone_account.username = username.strip().lower()
        rfone_account.display_name = display_name.strip()
        rfone_account.email = email
        account_service.set_password(session, rfone_account, password or secrets.token_urlsafe(32))
        rfone_account.status = 'ACTIVE'
        session.flush()
    elif new_account:
        rfone_account = account_service.create_account(session, username=username,
            display_name=display_name, password=password or secrets.token_urlsafe(32),
            status='ACTIVE', is_admin=False, email=email)
    else:
        if rfone_account.status != 'ACTIVE':
            raise StudentCreationError('Inactive account: an RF-One administrator must review it.')
        if rfone_account.email != email:
            raise StudentCreationError('Use the email already registered for this account. Changes require RF-One verification.')
    training_account = ensure_student_identity(session, rfone_account)
    registry.attach(session, person, rfone_account, training_account)
    if new_account:
        ws.profile(session, training_account.id).must_change_password = True
    session.flush()
    return rfone_account, training_account


def ensure_student_identity(session, rfone_account, *, require_direct=False, employee_course=False):
    """Share login-to-Training provisioning without changing person qualifications."""
    from sqlalchemy import select
    link = get_link_for_rfone_account(session, rfone_account.id)
    access = next((g for g in account_service.list_domain_access_for_account(session, rfone_account.id)
        if g.domain_code == TRAINING_DOMAIN_CODE), None)
    allowed = ('student', 'trainer') if employee_course else ('student',)
    if access is not None and (not access.enabled or effective_training_role(access.role_code) not in allowed):
        raise StudentCreationError('Existing Training access requires administrator review. No permissions were changed.')
    if link:
        training_account = session.get(m.TrainingAccount, link.training_account_id)
        if training_account.role not in allowed:
            raise StudentCreationError('The Training identity has a role other than student.')
    else:
        # A legacy Training name is not enough evidence to link a person.
        if session.scalar(select(m.TrainingAccount.id).where(m.TrainingAccount.username == rfone_account.username)):
            raise StudentCreationError('An existing Training identity requires explicit linking by an RF-One administrator.')
        training_account = training_service.create_account(session,
            display_name=rfone_account.display_name, username=rfone_account.username,
            password=secrets.token_urlsafe(32),
            role=effective_training_role(access.role_code) if employee_course and access else 'student')
        session.add(m.RFOneTrainingIdentityLink(rfone_account_id=rfone_account.id,
            training_account_id=training_account.id))
    if access is None or require_direct:
        account_service.set_domain_access(session, account_id=rfone_account.id,
            domain_code=TRAINING_DOMAIN_CODE, enabled=True, role_code='student')
    session.flush()
    return training_account


def _ascii_letters(value: str) -> str:
    import unicodedata
    decomposed = unicodedata.normalize('NFKD', value or '')
    return ''.join(c for c in decomposed if c.isascii() and c.isalpha())


def proposed_username(first_name: str, last_name: str) -> str:
    """First name + first three letters of the surname, each starting uppercase
    (Mario Rossi -> MarioRos; a shorter surname uses the letters available).
    Accents are folded and spaces/apostrophes dropped. Login normalization
    stores and compares usernames in lowercase, so 'MarioRos' signs in as
    'marioros' with any capitalization."""
    first, last = _ascii_letters(first_name), _ascii_letters(last_name)
    if not first or not last:
        raise StudentCreationError('Enter a first name and surname containing letters.')
    return first[:56].capitalize() + last[:3].capitalize()


def generate_username(session, first_name: str, last_name: str) -> str:
    """The proposed username, or the first free numbered variant (MarioRos2, …).
    Never reuses an existing RF-One or legacy Training username."""
    from sqlalchemy import select, func
    base = proposed_username(first_name, last_name)
    taken = {name.lower() for name in session.scalars(select(m.RFOneAccount.username)
        .where(func.lower(m.RFOneAccount.username).like(base.lower() + '%')))}
    taken |= {name.lower() for name in session.scalars(select(m.TrainingAccount.username)
        .where(func.lower(m.TrainingAccount.username).like(base.lower() + '%')))}
    candidate, index = base, 1
    while candidate.lower() in taken:
        index += 1
        candidate = f'{base}{index}'
    return candidate


def generate_initial_password(length: int = 14) -> str:
    """The configured temporary password, or a random one with upper, lower case letters and digits;
    visually ambiguous characters are excluded because it is typed from email."""
    # One temporary password for every new or reissued invitation, when configured.
    # The value is a service setting, never in the repository.
    configured = os.environ.get('TRAINING_INITIAL_PASSWORD', '').strip()
    if configured:
        if len(configured) < 8:
            raise ValueError('TRAINING_INITIAL_PASSWORD must contain at least 8 characters.')
        return configured
    upper, lower, digits = 'ABCDEFGHJKLMNPQRSTUVWXYZ', 'abcdefghijkmnopqrstuvwxyz', '23456789'
    alphabet = upper + lower + digits
    while True:
        value = ''.join(secrets.choice(alphabet) for _ in range(length))
        if any(c in upper for c in value) and any(c in lower for c in value) and any(c in digits for c in value):
            return value


def employee_student(db, employee, actor, account, student):
    """Provision access to an existing employee without enrollment or hiring transitions."""
    from sqlalchemy import select
    from rfone_data_store import access_profiles, employee_directory, people_registry
    from rfone_data_store.training import enrollment, workspace as ws

    if employee.active is False:
        raise ValueError('Choose an active employee.')
    email = account_service._validate_email_format((account and account.email) or employee.email or '')
    if enrollment.is_forwarding_email(email):
        raise ValueError(enrollment.FORWARDING_EMAIL_MESSAGE)
    if not (employee.display_name or '').strip():
        raise ValueError('Add a name to the employee card first.')
    people_registry.lock_identity_evidence(db, employee.display_name, email)
    account_service.check_email_available(db, email, exclude_account_id=account.id if account else None)
    if account is None:
        account = access_profiles.ensure_profile_account(db, f'employee:{employee.id}', actor.id)
    initial = None
    if account.status == 'INACTIVE':
        if (not access_profiles.unused_employee_login(db, account)
                or access_profiles.has_additional_role_access(db, employee.id, account.id)):
            raise StudentCreationError('Inactive account or existing access. Ask an RF-One administrator to review it.')
        names = employee.display_name.split()
        account.username = generate_username(db, names[0], names[-1]).lower()
        initial = generate_initial_password()
        account_service.set_password(db, account, initial)
        account_service.update_account(db, account, display_name=account.display_name, status='ACTIVE')
    if account.status != 'ACTIVE':
        raise StudentCreationError('Inactive RF-One account. Ask an administrator to review it.')
    if not account.email:
        account_service.request_account_email(db, account, email)
    direct = db.scalar(select(m.RFOneAccountDomainAccess).where(
        m.RFOneAccountDomainAccess.account_id == account.id,
        m.RFOneAccountDomainAccess.domain_code == TRAINING_DOMAIN_CODE))
    if direct and not direct.enabled:
        raise StudentCreationError('Training access was explicitly disabled.')
    if employee_directory.context_person_id(db, 'RFONE_ACCOUNT', account.id) is None:
        if access_profiles.has_additional_role_access(db, employee.id):
            raise StudentCreationError('Linking this login could grant additional access. Ask an administrator to review it.')
        employee_directory.link_context(db, employee_id=employee.id, kind='RFONE_ACCOUNT',
                                        target_id=account.id, account_id=actor.id)
    if student and not get_link_for_rfone_account(db, account.id):
        link_existing_training_account(db, rfone_account_id=account.id, training_account_id=student.id, sync_role=False)
    # /training/access authenticates before a company context is selected.
    student = ensure_student_identity(db, account, require_direct=direct is None, employee_course=True)
    profile = ws.profile(db, student.id)
    profile.employee_id = employee.id
    if initial:
        profile.must_change_password = True
    db.flush()
    return account, student, initial
