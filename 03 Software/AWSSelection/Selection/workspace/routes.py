"""Selection — the position workspace, internal side (SELECTION_AI_INTEGRATION_001).

The operational interface of the Selection Domain, transferred from the
approved Selection AI prototype. One process, five tabs at the same level
(SELECTION_PROCESS_REORGANIZATION_001): Selection (the Jobs list, where a Job
is created, configured and chosen), Applications, Evaluation, Interviews and
Decisions, the last four always about the current Job. A Job is a
`selection_workspace_positions` row: "Job" is only the name shown to people.

Access is RF-One's own: the RF-One account of the shared session, the
SELECTION Domain rule (`rfone_web_session.account_may_enter_domain`) and the
Domain role recorded on that access row in RF-One's account administration.
There is no login, account or invitation of Selection's own.

* RF-One administrator, or Selection role `OWNER`: sees and manages every
  position;
* Selection role `SUPERVISOR`: sees every position, changes nothing;
* any other enabled account: a manager, who sees and manages only the
  positions assigned to them.

Every route checks this server-side (`access_required`, `_position`), not
only the navigation. Business logic stays in the RF-One Data Store
(Selection services and `workspace_models`); this module is routing glue.
"""

from __future__ import annotations

import io
import json
import mimetypes
import secrets
from datetime import UTC, datetime, timedelta
from functools import wraps
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask import session as flask_session
from sqlalchemy import func, select

from rfone_data_store import display_format
from rfone_data_store import models as m
from rfone_data_store import public_entry
from rfone_data_store import rfone_account_service as account_svc
from rfone_data_store import rfone_web_session as shared_session
from rfone_data_store.selection import persistence
from rfone_data_store.selection import phone_interview_service as pi_svc
from rfone_data_store.selection import requirements_service as req_svc
from rfone_data_store.selection import workspace_models as ps
from rfone_data_store.selection.core import requirement_model as rm
from rfone_data_store.selection.industry import restaurant as restaurant_industry
from rfone_data_store.selection.industry.restaurant_templates import (
    seed_romes_flavours_phone_interview_questions, seed_sample_templates,
)
from rfone_data_store.selection.parsing.ai_client import AIProviderUnavailable

from . import adaptive_preselection as preselect, ai_adapter, engine, organization_adapter, mail_delivery, position_settings, ai_checks, training_invite, pdl_rule_application
from . import practical_test
from . import hire_setup
from . import not_selected_email
from .channels import CHANNEL_LABELS, CHANNELS
from .role_descriptions import ROLE_DESCRIPTIONS, default_description, is_default_or_empty
from . import job_ad

bp = Blueprint("positions", __name__)


class _Config:
    """Set once by `workspace.register_workspace`."""
    SessionFactory = None
    documents = None
    rfone_web_base_url = staticmethod(lambda: None)


_cfg = _Config()

SELECTION_DOMAIN = "SELECTION"
ROLE_OWNER, ROLE_SUPERVISOR, ROLE_MANAGER = "OWNER", "SUPERVISOR", "MANAGER"
ROLE_LABELS = {ROLE_OWNER: "Owner / administrator", ROLE_SUPERVISOR: "Supervisor (read only)",
               ROLE_MANAGER: "Manager of assigned positions"}
CLIENT_NAME = "Rome's Flavours"
DEFAULT_TIMEZONE = "America/New_York"
MAX_STANDARD_QUESTIONS = 6

FULL_ANALYSIS_ROLES = set(restaurant_industry.ROLE_CONFIGURATIONS)
ROLE_CHOICES = [
    ("SERVER", "Server"), ("FOH_SUPERVISOR", "FOH Team Leader"), ("BARTENDER", "Bartender"),
    ("HOST", "Host / Hostess"), ("BUSSER", "Busser"), ("FOOD_RUNNER", "Food Runner"),
    ("FOH_MANAGER", "FOH Manager"), ("LINE_COOK", "Line Cook"), ("PREP_COOK", "Prep Cook"),
    ("PIZZA_COOK", "Pizza Cook"), ("DISHWASHER", "Dishwasher"), ("SOUS_CHEF", "Sous Chef"), ("CHEF", "Chef"),
    ("BOH_MANAGER", "Kitchen Manager"), ("ASSISTANT_GENERAL_MANAGER", "Assistant General Manager"),
    ("GENERAL_MANAGER", "General Manager"),
]
from .role_catalog import RoleLabels, choices as job_role_choices, enabled as job_role_enabled
ROLE_LABEL = RoleLabels(dict(ROLE_CHOICES), lambda: _cfg.SessionFactory())
ROLE_LABEL_EN = {"SERVER": "Server", "FOH_SUPERVISOR": "Front of House Team Leader", "PIZZA_COOK": "Pizza Cook",
                 "DISHWASHER": "Dishwasher"}
# Names shown to people (SELECTION_PROCESS_REORGANIZATION_001); the stored statuses do not change.
JOB_STATUS_LABELS = {ps.DRAFT: "Draft", ps.OPEN: "Active", ps.CLOSED: "Closed"}
CURRENT_JOB_KEY = "selection_current_job"   # the Job every tab after Selection refers to
SECTIONS = ("selection", "applications", "evaluation", "interviews", "decisions")
DEFAULT_QUESTIONS = (
    "Are you looking for full-time or part-time work?",
    "Are you available to work weekends?",
    "Are you available to work closing shifts?",
    "When could you start training if offered the role?",
    "Why did you leave your last job?",
)


# ---------------------------------------------------------------------------
# Access (RF-One account, SELECTION Domain rule and Domain role)
# ---------------------------------------------------------------------------

class Actor:
    def __init__(self, account: m.RFOneAccount, role: str):
        self.id, self.name, self.role = account.id, shared_session.account_display_name(account), role

    @property
    def is_owner(self) -> bool:
        return self.role == ROLE_OWNER

    @property
    def supervises_all(self) -> bool:
        return self.role in (ROLE_OWNER, ROLE_SUPERVISOR)

    def can_view(self, position: ps.Position) -> bool:
        return self.supervises_all or position.manager_account_id == self.id

    def can_edit(self, position: ps.Position) -> bool:
        return self.is_owner or position.manager_account_id == self.id


def current_account(db) -> m.RFOneAccount | None:
    return shared_session.account_for_session(
        db, account_id=flask_session.get(shared_session.SESSION_ACCOUNT_KEY),
        session_version=flask_session.get(shared_session.SESSION_VERSION_KEY))


def actor_for(db, account: m.RFOneAccount | None) -> Actor | None:
    if account is None or not shared_session.account_may_enter_domain(db, account, SELECTION_DOMAIN):
        return None
    row = next((r for r in account_svc.list_domain_access_for_account(db, account.id)
                if r.domain_code == SELECTION_DOMAIN and r.enabled), None)
    role = ROLE_OWNER if account.is_admin else ((row.role_code or "").strip().upper() if row else "")
    # The Registry's "Domain administrator" role (code `admin`) manages the whole Domain: Owner here.
    if role == "ADMIN":
        role = ROLE_OWNER
    return Actor(account, role if role in ROLE_LABELS else ROLE_MANAGER)


def _to_rfone_login():
    base = _cfg.rfone_web_base_url()
    if base is None:
        abort(401)
    next_path = request.script_root + (request.full_path.rstrip("?") if request.method in ("GET", "HEAD") else "/")
    return redirect(f"{base}/login?{urlencode({'next': next_path})}")


def access_required(view):
    """RF-One login + SELECTION Domain, checked on every internal request."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        with _cfg.SessionFactory() as db:
            account = current_account(db)
            if account is None:
                return _to_rfone_login()
            actor = actor_for(db, account)
            if actor is None:
                abort(403)
            return view(db, actor, *args, **kwargs)
    return wrapper


@bp.before_request
def _csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        if not sent or not secrets.compare_digest(sent, flask_session.get(shared_session.SESSION_CSRF_KEY, "")):
            flash("Your session expired. The form was not saved; please try again.")
            return redirect(request.referrer or url_for(".dashboard"))
    return None


@bp.after_request
def _no_index(response):
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@bp.context_processor
def _globals():
    from .old_screening import enabled
    return {"csrf_token": lambda: shared_session.csrf_token(flask_session), "ai_policy": ai_adapter.current_policy(),
            "old_screening_enabled": enabled(),
            "GROUP_LABELS": ps.GROUP_LABELS, "DECISION_LABELS": ps.DECISION_LABELS, "ROLE_LABEL": ROLE_LABEL,
            "STATUS_LABELS": engine.STATUS_LABELS, "CRITICALITY_LABELS": engine.CRITICALITY_LABELS,
            "POSITION_STATUS_LABELS": JOB_STATUS_LABELS, "SOURCE_LABELS": ps.SOURCE_LABELS,
            "applications_url": applications_url, "tab_url": tab_url,
            "KIND_LABELS": ps.KIND_LABELS, "MESSAGE_KINDS": ps.MESSAGE_KINDS,
            "APPLICATION_STATUS_LABELS": ps.APPLICATION_STATUS_LABELS, "NOT_SELECTED_REASONS": ps.NOT_SELECTED_REASONS}


@bp.app_template_filter("local")
def _local(value, tz=None, fmt="%m/%d/%y %I:%M %p"):
    return display_format.local_datetime(value, tz or DEFAULT_TIMEZONE, fmt)


@bp.app_template_filter("anchor")
def _anchor(ref: str | None) -> str:
    """Evidence reference -> section of the candidate page."""
    if not ref:
        return "#cv"
    if ref.startswith("work_history["):
        return "#esperienza-" + ref.split("[", 1)[1].split("]", 1)[0]
    for key, target in (("certification", "#certificazioni"), ("skill", "#competenze"), ("language", "#lingue"),
                        ("education", "#formazione"), ("availability", "#disponibilita")):
        if key in ref:
            return target
    return "#cv"


def external_url(endpoint: str, **values) -> str:
    """An absolute link to give to a candidate: RF-One's official address
    when one is configured (`RFONE_PUBLIC_BASE_URL`), else this request's."""
    base = public_entry.public_base_url()
    if base:
        return base + url_for(endpoint, **values)
    return url_for(endpoint, _external=True, **values)


def _parse_local(date_value: str | None, time_value: str | None = None) -> datetime | None:
    """Reads a US date (12/07/26 or 12/07/2026) plus a 24-hour time from the
    time list (14:00). Still accepts the old one-field form (2026-12-07T14:00)."""
    date_value = (date_value or "").strip()
    time_value = (time_value or "").strip()
    if not date_value:
        return None
    if not time_value:
        try:
            return datetime.fromisoformat(date_value)
        except ValueError:
            return None
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            day = datetime.strptime(date_value, fmt)
            break
        except ValueError:
            continue
    else:
        return None
    try:
        hour, minute = (int(x) for x in time_value.split(":"))
        return day.replace(hour=hour, minute=minute)
    except ValueError:
        return None


def _to_utc(local_value: str | None, tz: str, time_value: str | None = None) -> datetime | None:
    naive = _parse_local(local_value, time_value)
    if naive is None:
        return None
    return naive.replace(tzinfo=ZoneInfo(tz)).astimezone(UTC).replace(tzinfo=None)


def _safe_back(value: str | None, default: str) -> str:
    return value if value and value.startswith("/") and not value.startswith("//") else default


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _restaurant_id(db) -> int:
    restaurant = db.scalars(select(m.Restaurant).order_by(m.Restaurant.id)).first()
    if restaurant is None:
        restaurant = m.Restaurant(name=CLIENT_NAME, default_currency="USD")
        db.add(restaurant)
        db.commit()
    return restaurant.id


def _position(db, actor: Actor, position_id: int, *, edit: bool = False) -> ps.Position:
    position = db.get(ps.Position, position_id)
    if position is None:
        abort(404)
    if not actor.can_view(position):   # an existing Job outside the person's scope (fix A1)
        abort(403)
    if edit and not actor.can_edit(position):
        abort(403)
    position_settings.bind(position)
    if request.method == "GET" and request.args.get("modal") != "1":
        flask_session[CURRENT_JOB_KEY] = position.id   # opening a Job's page makes it the current Job
    return position


def applications_url(position) -> str:
    return url_for("positions.position_detail",position_id=position.id,tab="candidature")


def tab_url(section: str, position) -> str:
    """Address of one of the five tabs for this Job."""
    if section == "selection":
        return url_for("positions.dashboard")
    if section == "applications":
        return applications_url(position)
    if section == "evaluation":
        return url_for("positions.evaluation", position_id=position.id)
    if section == "interviews":
        return url_for("positions.interviews", position_id=position.id)
    return url_for("positions.position_detail", position_id=position.id,
                   tab={"interviews": "colloqui", "decisions": "decisioni"}[section])


def _modal() -> bool:
    """The Job form opened in the modal window of the Selection tab (same pages, same saves, no shell)."""
    return request.values.get("modal") == "1"


def _current_job(db, actor) -> ps.Position | None:
    position = db.get(ps.Position, flask_session.get(CURRENT_JOB_KEY) or 0)
    return position if position is not None and actor.can_view(position) else None


def _pc(db, position, pc_id) -> ps.PositionCandidate:
    pc = db.get(ps.PositionCandidate, pc_id)
    if pc is None or pc.position_id != position.id:
        abort(404)
    return pc


def _manager_name(db, account_id: int) -> str:
    return shared_session.account_display_name(account_svc.get_account(db, account_id))


def _company_profile(db) -> ps.CompanyProfile:
    profile = db.scalars(select(ps.CompanyProfile)).first()
    if profile is None:
        profile = ps.CompanyProfile(text="")
        db.add(profile)
        db.flush()
    return profile


def _company_facts(db, location: str, position=None) -> dict:
    organization = organization_adapter.get_context(db, location)
    profile_text = position_settings.get(position)["profile"].strip() if position is not None else _company_profile(db).text.strip()
    facts = list(organization["facts"])
    if profile_text:
        facts.append("Position context: " + profile_text)
    return {"facts": facts, "missing": organization["missing"], "source": organization["source"],
            "timezone": organization["timezone"], "profile": profile_text}


def _appointments(db, pc_ids: list[int], *, include_cancelled: bool = False) -> list[ps.Appointment]:
    if not pc_ids:
        return []
    stmt = select(ps.Appointment).where(ps.Appointment.position_candidate_id.in_(pc_ids))
    if not include_cancelled:
        stmt = stmt.where(ps.Appointment.status == "CONFIRMED")
    return list(db.scalars(stmt.order_by(ps.Appointment.starts_at)).all())


def _candidate_cards(db, position: ps.Position) -> list[dict]:
    cards = []
    pcs = db.scalars(select(ps.PositionCandidate).where(ps.PositionCandidate.position_id == position.id)
                     .order_by(ps.PositionCandidate.added_at)).all()
    now = ps.utcnow()
    for pc in pcs:
        candidate, profile, view = engine.candidate_view(db, pc, position)
        proposals = engine.current_proposals(db, pc.id)
        latest = next((w for w in profile.work_history if w.is_current), None) or (
            max((w for w in profile.work_history if w.start_date), key=lambda w: w.start_date, default=None))
        application = engine.candidate_application(db, pc.id)
        upcoming = [a for a in _appointments(db, [pc.id]) if a.starts_at >= now - timedelta(hours=2)]
        cards.append({
            "pc": pc, "name": candidate.full_name or pc.declared_name or "(name not extracted)",
            "latest_role": (f"{latest.original_job_title or '?'} · {latest.employer or '?'}" if latest else None),
            "direct_months": view.breakdown.direct_role_months if view.role_config else None,
            "proposal": engine.leading_proposal(proposals), "decision": engine.current_decision(db, pc.id),
            "channel": CHANNEL_LABELS.get(pc.channel, pc.channel), "duplicates": engine.duplicate_notes(db, pc),
            "application": application, "next_appointment": upcoming[0] if upcoming else None,
        })
    return pdl_rule_application.apply(db, position, cards)


def _record_decision(db, actor, position, pc, decision, reason, note) -> None:
    lead = engine.leading_proposal(engine.current_proposals(db, pc.id))
    expected = ps.DECISION_TO_GROUP.get(decision)
    db.add(ps.Decision(
        position_candidate_id=pc.id, decision=decision, reason_code=reason if decision == ps.D_NOT_SELECTED else None,
        note=note, proposal_group=lead.group_code if lead else None, proposal_source=lead.source if lead else None,
        differs_from_proposal=bool(lead) and expected is not None and expected != lead.group_code,
        actor_account_id=actor.id, actor_name=actor.name))
    candidate = persistence.get_candidate(db, pc.candidate_id)
    detail = f"{candidate.full_name or pc.declared_name or 'Candidate'}: {ps.DECISION_LABELS[decision]}"
    if decision == ps.D_NOT_SELECTED:
        detail += f" — {ps.NOT_SELECTED_REASONS[reason]}"
    if lead and decision in ps.PRESELECTION_DECISIONS:
        detail += f" (proposal: {ps.GROUP_LABELS[lead.group_code]})"
    if note:
        detail += f". Note: {note}"
    ps.log_event(db, position_id=position.id, position_candidate_id=pc.id, kind="DECISION", detail=detail,
                 actor_id=actor.id, actor_name=actor.name)


def _first_name(db, pc) -> str | None:
    candidate = persistence.get_candidate(db, pc.candidate_id)
    name = (candidate.full_name or pc.declared_name or "").strip()
    return name.split()[0].title() if name else None


def _draft_message(db, actor, position, pc, kind: str, facts: str = "") -> ps.Message:
    """AI draft when active (no candidate data sent), else the standard English text. Never sent automatically."""
    source = "TEMPLATE"
    body = engine.STANDARD_MESSAGES[kind].format(title=position.title, location=position.location_label,
                                                  facts=facts or "").replace("  ", " ")
    if ai_adapter.current_policy().allows("message_drafting"):
        try:
            body = ai_adapter.draft_message(kind=kind, title=position.title, location=position.location_label,
                                            facts=facts)
            source = "AI"
        except AIProviderUnavailable as exc:
            flash(f"AI drafting unavailable ({exc}): standard text used.")
    message = ps.Message(position_candidate_id=pc.id, kind=kind, source=source,
                         body=engine.fill_placeholders(body, first_name=_first_name(db, pc), manager_name=actor.name))
    db.add(message)
    db.flush()
    return message


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@bp.route("/how-it-works")
@access_required
def how_it_works(db, actor):
    return render_template("workspace/how_it_works.html", actor=actor,
                           crumbs=[("How Selection works", None)])


@bp.route("/videos")
@access_required
def help_videos_page(db, actor):
    from . import help_videos
    return render_template("workspace/help_videos.html", actor=actor, videos=help_videos.items(),
                           crumbs=[("Hiring videos", None)])


@bp.route("/videos/<number>.mp4")
@access_required
def help_video_file(db, actor, number):
    from . import help_videos
    return help_videos.serve(_cfg.documents, number)


@bp.route("/")
@access_required
def dashboard(db, actor):
    """Selection tab: every Job the person may see, newest first, with the action that fits its state."""
    search = (request.args.get('q') or '').strip()[:120]
    positions = db.scalars(select(ps.Position).order_by(ps.Position.created_at.desc(), ps.Position.id.desc())).all()
    visible = [p for p in positions if actor.can_view(p)]
    counts = dict(db.execute(select(ps.PositionCandidate.position_id, func.count(ps.PositionCandidate.id))
                             .group_by(ps.PositionCandidate.position_id)).all())
    rows = []
    for position in visible:
        manager_name = _manager_name(db, position.manager_account_id)
        if search and search.casefold() not in ' '.join((position.title, ROLE_LABEL.get(position.role_code, ''),
                                                         position.location_label, manager_name)).casefold():
            continue
        rows.append({"position": position, "manager": manager_name, "total": counts.get(position.id, 0)})
    upcoming = []
    pcs = {pc.id: (pc, p) for p in visible for pc in db.scalars(
        select(ps.PositionCandidate).where(ps.PositionCandidate.position_id == p.id)).all()}
    now = ps.utcnow()
    for a in _appointments(db, list(pcs)):
        if now - timedelta(hours=2) <= a.starts_at <= now + timedelta(days=14):
            pc, p = pcs[a.position_candidate_id]
            candidate = persistence.get_candidate(db, pc.candidate_id)
            upcoming.append((a, p, {"pc": pc, "name": (candidate.full_name if candidate else None)
                                    or pc.declared_name or "(name not extracted)"}))
    return render_template('workspace/dashboard.html', actor=actor, rows=rows, upcoming=upcoming, search=search,
                           section="selection", current_job=_current_job(db, actor),
                           candidate_url=lambda p: external_url('careers.job_page', token=p.public_token))


@bp.route("/recruitment")
@access_required
def recruitment(db, actor):
    """One window on EXISTING Selection jobs, sources and publication funnels.

    Recruitment does not create candidates or copy applications. The source
    directory and the older publication-tracking subsystem are separate from
    the newer workspace Jobs until a verified attribution bridge exists.
    """
    from rfone_data_store.selection import acquisition_source_service as acq_svc
    from rfone_data_store.selection import channel_service as chan_svc
    from rfone_data_store.selection import channel_analytics_service as analytics_svc

    jobs = [p for p in db.scalars(select(ps.Position).order_by(
        ps.Position.created_at.desc(), ps.Position.id.desc())).all() if actor.can_view(p)]
    counts = dict(db.execute(select(ps.PositionCandidate.position_id, func.count(ps.PositionCandidate.id))
                             .group_by(ps.PositionCandidate.position_id)).all())
    wp = [p for p in jobs if "winter park" in (p.location_label or "").casefold()]
    md = [p for p in jobs if "mount dora" in (p.location_label or "").casefold()]
    rows = [{"position": p, "total": counts.get(p.id, 0)} for p in jobs]

    # Owners manage providers and can review aggregate channel costs.
    # Managers see only their own jobs, not the other business unit's sources.
    if actor.is_owner:
        sources = acq_svc.list_acquisition_sources(db, active_only=False)
        channels = chan_svc.list_channels(db, active_only=False)
        funnels = analytics_svc.get_channel_funnel_metrics(db)
    else:
        sources, channels, funnels = [], [], []
    return render_template(
        "workspace/recruitment.html", actor=actor, section="recruitment", rows=rows,
        wp_count=sum(counts.get(p.id, 0) for p in wp),
        md_count=sum(counts.get(p.id, 0) for p in md),
        sources=sources, channels=channels, funnels=funnels,
        current_job=_current_job(db, actor))


@bp.route('/configurazione')
@access_required
def configuration_legacy_redirect(db, actor):
    # Keep old global bookmarks; position-specific configuration stays separate.
    return redirect(url_for('.configuration'))


@bp.route("/profilo-aziendale", methods=["POST"])
@access_required
def company_profile(db, actor):
    abort(410)  # retired global write; it must never change every position


@bp.route("/posizioni/<int:position_id>/configuration", methods=["POST"])
@access_required
def position_configuration(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    profile = (request.form.get("profile") or "").strip()
    if len(profile) > 16000:
        flash("Position context can contain up to 16000 characters.")
        return _position_redirect(position, "configuration")
    values = {"profile": profile, **{key: request.form.get(key) == "1" for key, _, _ in position_settings.FEATURES}}
    position_settings.save(position, values, actor_name=actor.name)
    ps.log_event(db, position_id=position.id, kind="CONFIGURATION", actor_id=actor.id, actor_name=actor.name,
                 detail="Position configuration updated")
    db.commit()
    flash("Settings saved for this Job only.")
    return _position_redirect(position, "configuration")


@bp.route("/posizioni/<int:position_id>/configuration/test-ai", methods=["POST"])
@access_required
def position_ai_check(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    feature = request.form.get("feature", "")
    if feature not in {key for key, _, _ in position_settings.FEATURES}:
        abort(400)
    try:
        result = ai_checks.run(position, feature)
    except (AIProviderUnavailable, ValueError) as exc:
        result = {"ok": False, "summary": str(exc), "provider": ai_adapter.POLICY.provider_label}
    result["checked_at"] = ps.utcnow().isoformat(timespec="seconds") + "Z"
    data = position_settings.context(position)
    data.setdefault("ai_checks", {})[feature] = result
    position.organization_context_json = json.dumps(data, ensure_ascii=False)
    ps.log_event(db, position_id=position.id, kind="AI_CHECK", actor_id=actor.id, actor_name=actor.name,
                 detail=f"AI check {feature}: {'passed' if result['ok'] else 'failed'}")
    db.commit()
    flash("AI feature test passed." if result["ok"] else "AI feature test failed. See the result below.")
    return _position_redirect(position, "configuration")


# ---------------------------------------------------------------------------
# 1. CREATE POSITION
# ---------------------------------------------------------------------------

def _run_position_draft(db, actor, position, extra: str = "") -> None:
    position_settings.bind(position)
    company = _company_facts(db, position.location_label, position)
    try:
        draft = ai_adapter.draft_position(
            title=position.title, role=ROLE_LABEL_EN.get(position.role_code, ROLE_LABEL[position.role_code]),
            location=position.location_label, description=(position.description + "\n" + extra).strip(),
            company_facts=company["facts"], missing_facts=company["missing"])
    except AIProviderUnavailable as exc:
        flash(f"AI drafting unavailable: {exc}")
        return
    db.add(ps.PositionDraft(position_id=position.id, payload_json=json.dumps(draft, ensure_ascii=False),
                            provider_label=ai_adapter.POLICY.provider_label, created_by_account_id=actor.id))
    ps.log_event(db, position_id=position.id, kind="AI_DRAFT", actor_id=actor.id, actor_name=actor.name,
                 detail=f"AI proposed {len(draft['requirements'])} requirements, headcount and job ad (pending approval)")
    db.commit()


@bp.route("/posizioni/nuova", methods=["GET", "POST"])
@access_required
def position_new(db, actor):
    if actor.role == ROLE_SUPERVISOR:
        abort(403)
    managers = [a for a in account_svc.list_accounts(db) if a.status == "ACTIVE"
                and shared_session.account_may_enter_domain(db, a, SELECTION_DOMAIN)]
    company = _company_facts(db, request.form.get("location", ""))
    if request.method == "POST":
        role_code = request.form.get("role_code", "")
        title = request.form.get("title", "").strip() or ROLE_LABEL.get(role_code, "")
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip() or default_description(role_code) or job_ad.role_default(role_code, title)
        timezone = request.form.get("timezone", "").strip() or DEFAULT_TIMEZONE
        manager_id = request.form.get("manager_account_id", type=int) if actor.is_owner else actor.id
        try:
            ZoneInfo(timezone)
        except Exception:
            timezone = ""
        if not title or not job_role_enabled(db, role_code) or not location or not timezone or \
                manager_id not in {a.id for a in managers}:
            flash("Enter the Role, location, a valid time zone and the manager.")
            return render_template("workspace/position_new.html", actor=actor, roles=job_role_choices(db), managers=managers,
                                   form=request.form, company=company, default_tz=DEFAULT_TIMEZONE,
                                   full_roles=FULL_ANALYSIS_ROLES, standards=_role_standards(), role_descriptions=_role_texts(db),
                                   modal=_modal())
        restaurant_id = _restaurant_id(db)
        requirement_set = req_svc.create_requirement_set(
            db, restaurant_id=restaurant_id, name=f"{title} — {location}", target_role=role_code,
            location_label=location, description=description)
        position = ps.Position(
            title=title, role_code=role_code, location_label=location, timezone=timezone,
            description=description, manager_account_id=manager_id,
            created_by_account_id=actor.id, requirement_set_id=requirement_set.id,
            headcount=max(1, request.form.get("headcount", type=int) or 1),
            questions_json=json.dumps(list(DEFAULT_QUESTIONS)),
            job_ad_en=job_ad.role_default(role_code, title),
            organization_context_json=json.dumps({k: company[k] for k in ("facts", "missing", "source")}))
        db.add(position)
        db.flush()
        from . import old_screening, criterion_copies
        if old_screening.enabled():
            criterion_copies.ensure_research(db, position, restaurant_id=restaurant_id)
        ps.log_event(db, position_id=position.id, kind="CREATED", actor_id=actor.id, actor_name=actor.name,
                     detail=f"Job created: {title} ({ROLE_LABEL[role_code]}, {location}); "
                            f"manager {_manager_name(db, manager_id)}")
        db.commit()
        position_settings.save(position, {**position_settings.get(position), "profile": company["profile"]}, actor_name=actor.name)
        if sp_routes().has_profile(position):
            sp_routes().reset_to_role_standard(position)   # the Role's standard requirements and rules, copied
        db.commit()
        position_settings.bind(position)
        if ai_adapter.current_policy().allows("position_drafting"):
            _run_position_draft(db, actor, position)
        flask_session[CURRENT_JOB_KEY] = position.id
        return redirect(url_for(".job_edit", position_id=position.id, **({"modal": "1"} if _modal() else {})))
    return render_template("workspace/position_new.html", actor=actor, roles=job_role_choices(db), managers=managers, form={},
                           company=company, default_tz=DEFAULT_TIMEZONE, full_roles=FULL_ANALYSIS_ROLES, standards=_role_standards(), role_descriptions=_role_texts(db),
                                   modal=_modal())


def _role_standards() -> dict:
    """Read-only preview of each Role standard for the New Job page."""
    from .sp import profiles as spp
    from .sp import rules as sp_rules
    return {code: {"requirements": spp.default_requirements(code),
                   "rules": [r["name"] for r in sp_rules.catalogue(code)]} for code in spp.ROLES}


def sp_routes():
    from . import sp_routes as module   # imported late: sp_routes registers its routes on this blueprint
    return module


# ---------------------------------------------------------------------------
# Job form (Selection tab): Role, location, requirements, rules, ad, questions
# ---------------------------------------------------------------------------

def _role_texts(db):
    """Standard description for every Role in the list, including Roles created in RF-One with a
    generated code (found by their name), for the New Job form."""
    texts = {code: default_description(code) for code in ROLE_DESCRIPTIONS}
    for code, name in job_role_choices(db):
        texts.setdefault(code, job_ad.role_default(code, name))
    return {code: text for code, text in texts.items() if text}


def _job_form_context(db, actor, position) -> dict:
    sp_mod = sp_routes()
    from .sp import rules as sp_rules
    sp_role = sp_mod.has_profile(position)
    sp = sp_mod.state(position) if sp_role else None
    seed_sample_templates(db)
    restaurant_id = _restaurant_id(db)
    seed_romes_flavours_phone_interview_questions(db, restaurant_id=restaurant_id)
    db.commit()
    managers = [a for a in account_svc.list_accounts(db) if a.status == "ACTIVE"
                and shared_session.account_may_enter_domain(db, a, SELECTION_DOMAIN)]
    unapproved = position.approved_snapshot_id and (
        engine.requirements_changed_since_approval(db, position)
        or position.job_ad_en != (position.approved_job_ad_en or "")
        or position.questions_json != (position.approved_questions_json or "[]")
        or bool(sp and sp.get("editing")))
    return dict(role_default_ad=job_ad.role_default(position.role_code, position.title),
        actor=actor, position=position, section="selection", sp_role=sp_role, sp=sp, modal=_modal(),
        sp_rules=sp_rules.catalogue(position.role_code) if sp_role else [],
        rules_on=sp_rules.effective(position.role_code, (sp or {}).get("rules_draft") or (sp or {}).get("rules")),
        role_standard=spp_standard(position.role_code), roles=job_role_choices(db, current=position.role_code), managers=managers,
        requirements=engine.active_requirements(db, position), templates=req_svc.list_templates(db),
        drafts=db.scalars(select(ps.PositionDraft).where(ps.PositionDraft.position_id == position.id,
                                                         ps.PositionDraft.status == "PROPOSED")
                          .order_by(ps.PositionDraft.id.desc())).all(),
        standard_pool=[d.question_text for d in pi_svc.list_question_definitions(db, restaurant_id=restaurant_id)
                       if not d.is_courtesy],
        categories=ai_adapter.CATEGORY_LABELS_EN, trainability=engine.TRAINABILITY_LABELS,
        can_edit=actor.can_edit(position), configuration=position_settings.get(position),
        configuration_features=position_settings.FEATURES, platform_policy=ai_adapter.POLICY,
        unapproved=unapproved, manager=_manager_name(db, position.manager_account_id),
        crumbs=[("New Job" if position.status == ps.DRAFT and not position.approved_snapshot_id else
                 f"{ROLE_LABEL.get(position.role_code, position.role_code)} · {position.location_label}", None)])


def spp_standard(role_code: str) -> list[dict]:
    from .sp import profiles as spp
    return spp.default_requirements(role_code) if role_code in spp.ROLES else []


@bp.route("/posizioni/<int:position_id>/job")
@access_required
def job_edit(db, actor, position_id):
    position = _position(db, actor, position_id)
    return render_template("workspace/job_form.html", **_job_form_context(db, actor, position))


def _save_selection_requirements(db, position, form) -> None:
    """Requirements of a Role without a CV Selection SP profile: Selection's own requirement set."""
    for r in engine.active_requirements(db, position):
        if form.get(f"req_remove_{r.id}"):
            req_svc.deactivate_requirement(db, r.id)
            continue
        fields = _requirement_fields({k[len("req_"):-len(f"_{r.id}")]: v for k, v in form.items()
                                      if k.startswith("req_") and k.endswith(f"_{r.id}")})
        if fields["name"]:
            req_svc.update_requirement(db, r.id, **fields)
    new = _requirement_fields({k[len("req_new_"):]: v for k, v in form.items() if k.startswith("req_new_")})
    if new["name"]:
        req_svc.add_requirement(db, position.requirement_set_id, assessment_stages=engine.DEFAULT_STAGES, **new)


def _save_sp_requirements(position, sp, form) -> None:
    """Requirements and rules of a Role with a CV Selection SP profile, in the Job's copy only."""
    from .sp import profiles as spp
    from .sp import rules as sp_rules
    draft = []
    for r in sp["requirements_draft"]:
        if r["id"].startswith("custom") and form.get(f"sp_remove_{r['id']}"):
            continue
        if form.get(f"sp_crit_{r['id']}") in spp.CRITICALITY_LABELS:
            r["criticality"] = form[f"sp_crit_{r['id']}"]
        weight = form.get(f"sp_weight_{r['id']}", type=int)
        if weight is not None:
            r["weight"] = max(0, min(100, weight))
        r["active"] = bool(form.get(f"sp_active_{r['id']}"))
        draft.append(r)
    name = (form.get("sp_new_name") or "").strip()
    if name:
        index = 1 + max([int(r["id"][6:]) for r in draft if r["id"].startswith("custom") and r["id"][6:].isdigit()]
                        or [0])
        draft.append({**spp.custom_requirement(index, name, form.get("sp_new_look_for") or name,
                                               form.get("sp_new_crit") or spp.PREFERRED,
                                               form.get("sp_new_weight", type=int) or 5), "active": True})
    sp["requirements_draft"] = draft
    sp["rules_draft"] = {rule["id"]: bool(form.get(f"rule_{rule['id']}"))
                         for rule in sp_rules.catalogue(position.role_code) if rule["switchable"]}
    approved = sp.get("approved")
    chosen = [{k: v for k, v in r.items() if k != "active"} for r in sp_routes().active_requirements(draft)]
    sp["editing"] = bool(approved) and (approved["requirements"] != chosen
                                        or sp_rules.effective(position.role_code, sp["rules_draft"]) != sp.get("rules"))


def _sync_selection_requirements(db, position, approved_requirements: list[dict]) -> None:
    """The approved CV Selection SP requirements become the Job's Selection requirement set, which the
    application page, the existing engines and the approval snapshot read. Derived, never edited apart."""
    wanted = [(r["name"], r["look_for"], r["criticality"]) for r in approved_requirements]
    existing = engine.active_requirements(db, position)
    if [(r.name, r.description, r.criticality) for r in existing] == wanted:
        return
    for r in existing:
        req_svc.deactivate_requirement(db, r.id)
    for name, look_for, criticality in wanted:
        req_svc.add_requirement(db, position.requirement_set_id, name=name, description=look_for,
                                category="Experience", criticality=criticality,
                                trainability=rm.TRAINABILITY_UNKNOWN, assessment_stages=engine.DEFAULT_STAGES)


@bp.route("/posizioni/<int:position_id>/job", methods=["POST"])
@access_required
def job_save(db, actor, position_id):
    """Save Draft / Confirm & Publish: every field of the Job form in one save."""
    position = _position(db, actor, position_id, edit=True)
    form, sp_mod = request.form, sp_routes()
    role_code = form.get("role_code") or position.role_code
    if role_code != position.role_code and not job_role_enabled(db, role_code):
        flash('Il ruolo selezionato non è disponibile per nuove posizioni.')
        return redirect(url_for('.job_edit', position_id=position.id))
    role_changed = position.status == ps.DRAFT and job_role_enabled(db, role_code) and role_code != position.role_code
    location = (form.get("location") or "").strip() or position.location_label
    timezone = (form.get("timezone") or "").strip() or position.timezone
    try:
        ZoneInfo(timezone)
    except Exception:
        timezone = position.timezone
    if role_changed:
        position.role_code = role_code
        from . import old_screening, criterion_copies
        if old_screening.enabled():
            criterion_copies.ensure_research(db, position, restaurant_id=_restaurant_id(db))
    position.title = (form.get("title") or "").strip() or ROLE_LABEL.get(position.role_code, position.title)
    position.location_label, position.timezone = location, timezone
    position.description = (form.get("description") or "").strip()
    if role_changed and is_default_or_empty(position.description):
        position.description = default_description(position.role_code)
    if not position.description:
        # Left empty (the standard text shows in gray): the Job keeps its Role's standard description.
        position.description = job_ad.role_default(position.role_code, position.title)
    if actor.is_owner and form.get("manager_account_id", type=int):
        position.manager_account_id = form.get("manager_account_id", type=int)
    position.headcount = max(1, form.get("headcount", type=int) or 1)
    position.job_ad_en = job_ad.or_default(form.get("job_ad_en"), position.role_code, position.title)
    questions = [q.strip() for q in (form.get("questions") or "").splitlines() if q.strip()]
    position.questions_json = json.dumps(questions[:MAX_STANDARD_QUESTIONS])
    if len(questions) > MAX_STANDARD_QUESTIONS:
        flash(f"Kept the first {MAX_STANDARD_QUESTIONS} questions: the interview should take about 5 minutes.")
    profile = (form.get("profile") or "").strip()[:16000]
    position_settings.save(position, {"profile": profile, **{key: form.get(f"feat_{key}") == "1"
                                                             for key, _, _ in position_settings.FEATURES}},
                           actor_name=actor.name)
    if role_changed:
        req_svc.update_requirement_set(db, position.requirement_set_id, target_role=role_code)
        if sp_mod.has_profile(position):
            sp_mod.reset_to_role_standard(position)
        flash(f"Role changed to {ROLE_LABEL[role_code]}: its standard requirements and rules are loaded. "
              "Review them, then save.")
    elif sp_mod.has_profile(position):
        sp = sp_mod.state(position)
        _save_sp_requirements(position, sp, form)
        sp_mod.save_state(position, sp)
    else:
        _save_selection_requirements(db, position, form)
    ps.log_event(db, position_id=position.id, kind="DETAILS", actor_id=actor.id, actor_name=actor.name,
                 detail=f"Job saved: {ROLE_LABEL.get(position.role_code)}, {position.location_label}, "
                        f"{position.headcount} person(s), {len(position.questions)} standard questions")
    db.commit()
    edit_again = redirect(url_for(".job_edit", position_id=position.id, **({"modal": "1"} if _modal() else {})))
    finished = render_template("workspace/modal_done.html") if _modal() else redirect(url_for(".dashboard"))
    if role_changed:
        return edit_again
    if form.get("action") == "publish_ad":
        return _publish_job_ad(db, actor, position, edit_again, finished)
    if form.get("action") != "publish":
        flash("Draft saved. You can continue later from the Jobs list." if position.status == ps.DRAFT
              else "Changes saved. Confirm them to make them effective.")
        return finished
    if sp_mod.has_profile(position):
        sp = sp_mod.state(position)
        problem = sp_mod.approve(position, sp, actor.name)
        if problem:
            flash(problem)
            return edit_again
        if not _approval_problems(db, position, sp["approved"]["requirements"]):
            sp_mod.save_state(position, sp)
            _sync_selection_requirements(db, position, sp["approved"]["requirements"])
            db.commit()
    first_publication = position.approved_snapshot_id is None
    if not _approve_position(db, actor, position):
        return edit_again
    if sp_mod.has_profile(position) and not position_settings.bind(position).allows("cv_evaluation"):
        flash("Note: AI résumé evaluation is off for this Job, so uploaded CVs are not analyzed.")
    if not first_publication:
        flash("Changes confirmed: the application page and the analysis use them now.")
    return finished


@bp.route("/posizioni/<int:position_id>")
@access_required
def position_detail(db, actor, position_id):
    position = _position(db, actor, position_id)
    tab = request.args.get("tab") or ("posizione" if position.status == ps.DRAFT else "candidature")
    if tab in ("posizione", "configuration"):
        return redirect(url_for(".job_edit", position_id=position.id))   # the Job form, in the Selection tab
    if tab in ("candidature", "valutazione"):
        from .candidate_board import render_board
        return render_board(db,actor,position)
    cards = _candidate_cards(db, position)
    columns = {g: [] for g in ps.GROUP_ORDER}
    pending, decided = [], {d: [] for d in ps.DECISION_LABELS}
    for card in cards:
        if card["decision"]:
            decided[card["decision"].decision].append(card)
        elif card["proposal"]:
            columns[card["proposal"].group_code].append(card)
        else:
            pending.append(card)
    seed_sample_templates(db)
    restaurant_id = _restaurant_id(db)
    seed_romes_flavours_phone_interview_questions(db, restaurant_id=restaurant_id)
    db.commit()
    standard_pool = [d.question_text for d in pi_svc.list_question_definitions(db, restaurant_id=restaurant_id)
                     if not d.is_courtesy]
    drafts = db.scalars(select(ps.PositionDraft).where(ps.PositionDraft.position_id == position.id,
                                                       ps.PositionDraft.status == "PROPOSED")
                        .order_by(ps.PositionDraft.id.desc())).all()
    events = db.scalars(select(ps.Event).where(ps.Event.position_id == position.id).order_by(ps.Event.id.desc())).all()
    pc_ids = [c["pc"].id for c in cards]
    appointments = _appointments(db, pc_ids, include_cancelled=True)
    offers = list(db.scalars(select(ps.SlotOffer).where(ps.SlotOffer.position_candidate_id.in_(pc_ids),
                                                        ps.SlotOffer.status == "OPEN")).all()) if pc_ids else []
    names = {c["pc"].id: c["name"] for c in cards}
    days: dict[str, list] = {}
    for a in appointments:
        days.setdefault(_local(a.starts_at, position.timezone, "%A, %B %d, %Y"), []).append(a)
    unapproved = position.approved_snapshot_id and (
        engine.requirements_changed_since_approval(db, position)
        or position.job_ad_en != (position.approved_job_ad_en or "")
        or position.questions_json != (position.approved_questions_json or "[]"))
    return render_template(
        "workspace/position.html", actor=actor, position=position, tab=tab, cards=cards, columns=columns, pending=pending,
        decided=decided, manager=_manager_name(db, position.manager_account_id),
        requirements=engine.active_requirements(db, position), drafts=drafts,
        templates=req_svc.list_templates(db), events=events, channels=CHANNELS, unapproved=unapproved,
        can_edit=actor.can_edit(position), categories=ai_adapter.CATEGORY_LABELS_EN,
        trainability=engine.TRAINABILITY_LABELS, full_analysis=position.role_code in FULL_ANALYSIS_ROLES,
        public_url=external_url("careers.job_page", token=position.public_token), standard_pool=standard_pool,
        days=days, offers=offers, names=names, now=ps.utcnow(),
        hired=len(decided[ps.D_HIRED]), configuration=position_settings.get(position),
        hire_missing=hire_setup.missing(db, position), hire_labels=hire_setup.labels(db, position),
        hire_sites=hire_setup.site_options(db), hire_roles=hire_setup.role_options(db),
        hire_suggested_role=hire_setup.suggested_role_id(db, position),
        configuration_features=position_settings.FEATURES, ai_checks=position_settings.context(position).get("ai_checks", {}),
        platform_policy=ai_adapter.POLICY, section={"colloqui": "interviews", "decisioni": "decisions"}.get(
            tab, "applications"),
        company=_company_facts(db, position.location_label, position))


def _position_redirect(position, tab="posizione"):
    if tab in ("posizione", "configuration"):
        return redirect(url_for(".job_edit", position_id=position.id, **({"modal": "1"} if _modal() else {})))
    return redirect(url_for(".position_detail", position_id=position.id, tab=tab))


@bp.route("/posizioni/<int:position_id>/ai-bozza", methods=["POST"])
@access_required
def position_ai_draft(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    _run_position_draft(db, actor, position, request.form.get("extra", ""))
    return _position_redirect(position)


@bp.route("/posizioni/<int:position_id>/bozza/<int:draft_id>", methods=["POST"])
@access_required
def position_draft_use(db, actor, position_id, draft_id):
    position = _position(db, actor, position_id, edit=True)
    draft = db.get(ps.PositionDraft, draft_id)
    if draft is None or draft.position_id != position.id or draft.status != "PROPOSED":
        abort(404)
    if request.form.get("action") == "discard":
        draft.status = "DISCARDED"
        detail = "AI draft discarded"
    else:
        chosen = set(request.form.getlist("item"))
        used = 0
        for index, item in enumerate(draft.payload["requirements"]):
            if str(index) not in chosen:
                continue
            description = item["description"]
            if item["cv_keywords"]:
                description = f"{description}\nRésumé keywords: {', '.join(item['cv_keywords'])}".strip()
            req_svc.add_requirement(db, position.requirement_set_id, name=item["name"], description=description,
                                    category=item["category"], criticality=item["criticality"],
                                    trainability=item["trainability"], assessment_stages=engine.DEFAULT_STAGES,
                                    guidance_notes=item.get("why") or None)
            used += 1
        if request.form.get("use_ad") and draft.payload.get("job_ad_en"):
            position.job_ad_en = draft.payload["job_ad_en"]
        if request.form.get("use_headcount") and draft.payload.get("headcount"):
            position.headcount = draft.payload["headcount"]
        draft.status = "USED"
        detail = f"AI draft used: {used} requirements" + (", job ad" if request.form.get("use_ad") else "") + \
                 (", headcount" if request.form.get("use_headcount") else "") + " (pending approval)"
    ps.log_event(db, position_id=position.id, kind="AI_DRAFT", detail=detail, actor_id=actor.id, actor_name=actor.name)
    db.commit()
    return _position_redirect(position)


@bp.route("/posizioni/<int:position_id>/dettagli", methods=["POST"])
@access_required
def position_details(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    position.headcount = max(1, request.form.get("headcount", type=int) or 1)
    position.job_ad_en = job_ad.or_default(request.form.get("job_ad_en"), position.role_code, position.title)
    questions = [q.strip() for q in (request.form.get("questions") or "").splitlines() if q.strip()]
    position.questions_json = json.dumps(questions[:MAX_STANDARD_QUESTIONS])
    if len(questions) > MAX_STANDARD_QUESTIONS:
        flash(f"Kept the first {MAX_STANDARD_QUESTIONS} questions: the interview should take about 5 minutes.")
    ps.log_event(db, position_id=position.id, kind="DETAILS", actor_id=actor.id, actor_name=actor.name,
                 detail=f"Details updated: {position.headcount} opening(s), job ad and {len(position.questions)} standard questions")
    db.commit()
    flash("Saved. Approve the changes to make them effective.")
    return _position_redirect(position)


def _requirement_fields(form) -> dict:
    criticality, trainability, category = form.get("criticality"), form.get("trainability"), form.get("category")
    return {
        "name": (form.get("name") or "").strip(),
        "description": (form.get("description") or "").strip() or None,
        "category": category if category in ai_adapter.CATEGORY_LABELS_EN else "Other",
        "criticality": criticality if criticality in rm.CRITICALITY_LEVELS else rm.PREFERRED,
        "trainability": trainability if trainability in rm.TRAINABILITY_LEVELS else rm.TRAINABILITY_UNKNOWN,
    }


@bp.route("/posizioni/<int:position_id>/requisiti/aggiungi", methods=["POST"])
@access_required
def requirement_add(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    fields = _requirement_fields(request.form)
    if not fields["name"]:
        flash("The requirement needs a name.")
        return _position_redirect(position)
    req_svc.add_requirement(db, position.requirement_set_id, assessment_stages=engine.DEFAULT_STAGES, **fields)
    ps.log_event(db, position_id=position.id, kind="REQUIREMENT", actor_id=actor.id, actor_name=actor.name,
                 detail=f"Requirement added: {fields['name']} ({engine.CRITICALITY_LABELS[fields['criticality']]})")
    db.commit()
    return _position_redirect(position)


@bp.route("/posizioni/<int:position_id>/requisiti/<int:requirement_id>", methods=["POST"])
@access_required
def requirement_edit(db, actor, position_id, requirement_id):
    position = _position(db, actor, position_id, edit=True)
    requirement = db.get(m.Requirement, requirement_id)
    if requirement is None or requirement.requirement_set_id != position.requirement_set_id:
        abort(404)
    if request.form.get("action") == "remove":
        req_svc.deactivate_requirement(db, requirement_id)
        detail = f"Requirement removed: {requirement.name}"
    else:
        fields = _requirement_fields(request.form)
        if not fields["name"]:
            flash("The requirement needs a name.")
            return _position_redirect(position)
        req_svc.update_requirement(db, requirement_id, **fields)
        detail = f"Requirement updated: {fields['name']}"
    ps.log_event(db, position_id=position.id, kind="REQUIREMENT", detail=detail, actor_id=actor.id, actor_name=actor.name)
    db.commit()
    return _position_redirect(position)


@bp.route("/posizioni/<int:position_id>/requisiti/modello", methods=["POST"])
@access_required
def requirement_from_template(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    template = req_svc.get_template(db, request.form.get("template_id", type=int) or 0)
    if template is None:
        abort(404)
    for item in sorted(template.items, key=lambda i: i.display_order):
        if item.is_active:
            req_svc.add_requirement(
                db, position.requirement_set_id, name=item.name, description=item.description, category=item.category,
                criticality=item.criticality, trainability=item.trainability,
                assessment_stages=list(item.assessment_stages or engine.DEFAULT_STAGES),
                evidence_positive=item.evidence_positive, evidence_contrary=item.evidence_contrary,
                evidence_insufficient=item.evidence_insufficient, guidance_notes=item.guidance_notes)
    ps.log_event(db, position_id=position.id, kind="REQUIREMENT", actor_id=actor.id, actor_name=actor.name,
                 detail=f"Requirements copied from the existing template «{template.name}» (review before approval)")
    db.commit()
    return _position_redirect(position)


def _approval_problems(db, position, requirements) -> list[str]:
    missing = [label for label, ok in (("at least one requirement", requirements),
                                       ("the job ad text", position.job_ad_en.strip()),
                                       ("at least one standard question", position.questions)) if not ok]
    problems = ["Cannot publish yet; missing: " + "; ".join(missing) + "."] if missing else []
    if "[" in position.job_ad_en and "]" in position.job_ad_en:
        problems.append("The job ad still contains placeholders in square brackets. Complete or remove them.")
    from . import job_ad
    ad_problem = job_ad.problem(position.job_ad_en) if position.job_ad_en.strip() else None
    if ad_problem:
        problems.append(ad_problem)
    return problems


@bp.route("/posizioni/<int:position_id>/approva", methods=["POST"])
@access_required
def position_approve(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    if not _approve_position(db, actor, position):
        return _position_redirect(position)
    return _position_redirect(position, "candidature")


def _publish_job_ad(db, actor, position, edit_again, finished):
    """Publish job ad (SELECTION_PUBLISH_JOB_AD_001): only the job ad text of an Active or Closed Job goes
    live on its application page and on the website's Careers list. Nothing else is confirmed: no new
    requirements version, no change to the confirmed questions and no candidate is evaluated again,
    because the evaluation reads the requirements, never the ad. Confirm changes stays the way to
    confirm everything else."""
    if position.approved_snapshot_id is None:
        flash("Publish the Job first with Confirm & Publish.")
        return edit_again
    from . import job_ad
    ad_problem = job_ad.problem(position.job_ad_en)
    if ad_problem:
        flash(ad_problem)
        return edit_again
    if position.job_ad_en == (position.approved_job_ad_en or ""):
        flash("This job ad is already published.")
        return finished
    position.approved_job_ad_en = position.job_ad_en
    ps.log_event(db, position_id=position.id, kind="AD_PUBLISHED", actor_id=actor.id, actor_name=actor.name,
                 detail="Job ad published (text only: requirements, questions and candidate evaluations unchanged)")
    db.commit()
    flash("Job ad published on the application page and the website. No candidate was evaluated again.")
    return finished


def _approve_position(db, actor, position) -> bool:
    """Approve requirements, job ad and questions; a Draft Job becomes Active. False (with the reasons
    flashed) when something required is missing."""
    requirements = engine.active_requirements(db, position)
    problems = _approval_problems(db, position, requirements)
    for problem in problems:
        flash(problem)
    if problems:
        return False
    if not any(r.criticality == rm.MUST_HAVE for r in requirements):
        flash("No requirement is marked Must-have, so the proposal cannot distinguish between candidates.")
    snapshot = req_svc.create_requirement_set_snapshot(db, position.requirement_set_id)
    first_approval = position.approved_snapshot_id is None
    position.approved_snapshot_id = snapshot.id
    position.approved_job_ad_en, position.approved_questions_json = position.job_ad_en, position.questions_json
    position.approved_by_account_id, position.approved_at = actor.id, ps.utcnow()
    if position.status == ps.DRAFT:
        position.status = ps.OPEN
    ps.log_event(db, position_id=position.id, kind="APPROVED", actor_id=actor.id, actor_name=actor.name,
                 detail=f"Job confirmed and published (requirements v{snapshot.version}: {len(requirements)}; "
                        f"{position.headcount} opening(s); {len(position.questions)} standard questions)")
    db.commit()
    for pc in db.scalars(select(ps.PositionCandidate).where(ps.PositionCandidate.position_id == position.id)).all():
        engine.analyze(db, position, pc, actor_id=actor.id, actor_name=actor.name)
    if first_approval:
        flash("Job active: the application page is open.")
    return True


@bp.route("/posizioni/<int:position_id>/stato", methods=["POST"])
@access_required
def position_status(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    if request.form.get("action") == "close":
        position.status, position.closed_at = ps.CLOSED, ps.utcnow()
        detail = "Job closed: the application page no longer accepts applications"
    elif request.form.get('action') == 'reopen':
        position.status, position.closed_at = (ps.OPEN if position.approved_snapshot_id else ps.DRAFT), None
        detail = 'Job reopened' if position.status == ps.OPEN else 'Draft Job: complete and publish it to open it'
    else:
        abort(400)
    ps.log_event(db, position_id=position.id, kind="STATUS", detail=detail, actor_id=actor.id, actor_name=actor.name)
    db.commit()
    flash(detail)
    if request.form.get('back'):
        return redirect(_safe_back(request.form.get('back'), url_for('.dashboard')))
    return _position_redirect(position, "decisioni")


# ---------------------------------------------------------------------------
# 2. RECEIVE APPLICATIONS (manager side)
# ---------------------------------------------------------------------------

@bp.route("/posizioni/<int:position_id>/cv", methods=["POST"])
@access_required
def cv_upload(db, actor, position_id):
    # Historical manual-upload form uses the same extraction-only implementation.
    from .sp_routes import sp_upload
    return sp_upload.__wrapped__(db, actor, position_id)


@bp.route("/posizioni/<int:position_id>/rianalizza", methods=["POST"])
@access_required
def reanalyze(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    for pc in db.scalars(select(ps.PositionCandidate).where(ps.PositionCandidate.position_id == position.id)).all():
        engine.analyze(db, position, pc, actor_id=actor.id, actor_name=actor.name)
    flash("Evaluation updated using the approved version.")
    return _position_redirect(position, "valutazione")


# ---------------------------------------------------------------------------
# 3. EVALUATE
# ---------------------------------------------------------------------------

def _job_candidates(db, position) -> list[dict]:
    """The current Job's candidates for the Evaluation search: name, contacts, file name, current decision."""
    out = []
    # Roles read by CV Selection SP: the name verified by its analysis, when Selection's rule reading has none.
    sp_names = {pc_id: (json.loads(p.payload_json).get("analysis") or {}).get("full_name")
                for pc_id, p in sp_routes()._results(db, position).items()}
    for pc in db.scalars(select(ps.PositionCandidate).where(ps.PositionCandidate.position_id == position.id)
                         .order_by(ps.PositionCandidate.added_at.desc())).all():
        candidate = persistence.get_candidate(db, pc.candidate_id)
        raw = _raw_resume(db, pc)
        out.append({"pc": pc, "name": (candidate.full_name if candidate else None) or pc.declared_name
                    or sp_names.get(pc.id)
                    or (raw.original_filename if raw else None) or f"Candidate {pc.id}",
                    "email": (candidate.email if candidate else None) or pc.declared_email or "",
                    "phone": (candidate.phone if candidate else None) or pc.declared_phone or "",
                    "filename": (raw.original_filename if raw else "") or "",
                    "decision": engine.current_decision(db, pc.id)})
    return pdl_rule_application.apply(db, position, out)


@bp.route("/posizioni/<int:position_id>/evaluation")
@access_required
def evaluation(db, actor, position_id):
    """Evaluation tab opened directly: find a candidate of the current Job, then open the dossier."""
    position = _position(db, actor, position_id)
    if request.args.get("pc", type=int):
        return redirect(url_for(".candidate_detail", position_id=position.id, pc_id=request.args.get("pc", type=int)))
    search = (request.args.get("q") or "").strip()[:120]
    rows = _job_candidates(db, position)
    if search:
        rows = [r for r in rows if search.casefold() in " ".join((r["name"], r["email"], r["phone"],
                                                                  r["filename"])).casefold()]
    return render_template("workspace/evaluation.html", actor=actor, position=position, rows=rows, search=search,
                           section="evaluation", crumbs=[("Evaluation", None)])


@bp.route("/posizioni/<int:position_id>/candidati/<int:pc_id>")
@access_required
def candidate_detail(db, actor, position_id, pc_id):
    position = _position(db, actor, position_id)
    pc = _pc(db, position, pc_id)
    flask_session["selection_current_candidate"] = pc.id   # Interviews opens on the same candidate
    candidate, profile, view = engine.candidate_view(db, pc, position)
    proposals = engine.current_proposals(db, pc.id)
    preselection = preselect.latest_profile(db, pc.id)
    preselection_reviews = db.scalars(select(ps.Event).where(
        ps.Event.position_candidate_id == pc.id, ps.Event.kind == "AI_PRESELECTION_REVIEW"
    ).order_by(ps.Event.id.desc())).all()
    decisions = db.scalars(select(ps.Decision).where(ps.Decision.position_candidate_id == pc.id)
                           .order_by(ps.Decision.id.desc())).all()
    ai = proposals.get(ps.SOURCE_AI)
    messages = db.scalars(select(ps.Message).where(ps.Message.position_candidate_id == pc.id)
                          .order_by(ps.Message.id.desc())).all()
    offers = db.scalars(select(ps.SlotOffer).where(ps.SlotOffer.position_candidate_id == pc.id)
                        .order_by(ps.SlotOffer.id.desc())).all()
    return render_template(
        "workspace/candidate.html", actor=actor, position=position, pc=pc, candidate=candidate, profile=profile, view=view,
        rules=proposals.get(ps.SOURCE_RULES), ai=ai, ai_by_id={i["id"]: i for i in ai.payload["items"]} if ai else {},
        lead=engine.leading_proposal(proposals), decision=engine.current_decision(db, pc.id), decisions=decisions,
        preselection=preselection, preselection_reviews=preselection_reviews,
        duplicates=engine.duplicate_notes(db, pc), channel=CHANNEL_LABELS.get(pc.channel, pc.channel),
        can_edit=actor.can_edit(position), full_analysis=view.role_config is not None,
        application=engine.candidate_application(db, pc.id), answers=engine.answers(db, pc.id),
        appointments=_appointments(db, [pc.id], include_cancelled=True), offers=offers, messages=messages,
        mail_recipient=mail_delivery.email_for(db, pc), deliveries=_deliveries(db, pc),
        mail_status_labels=mail_delivery.STATUS_LABELS,
        slot_url=lambda o: external_url("careers.slot_page", token=o.token), now=ps.utcnow(),
        practical=practical_test.history(db, pc.id), practical_ok=practical_test.approved(db, pc.id),
        hire_missing=hire_setup.missing(db, position), hire_labels=hire_setup.labels(db, position),
        hire_sites=hire_setup.site_options(db), hire_roles=hire_setup.role_options(db),
        hire_suggested_role=hire_setup.suggested_role_id(db, position),
        practical_labels=practical_test.RESULT_LABELS, today=datetime.now(ZoneInfo(position.timezone)).date().isoformat(),
        section="evaluation", sp_dossier=sp_routes().dossier(db, position, pc.id),
        history=sp_routes().history(db, position, pc), job_candidates=_job_candidates(db, position))


def _raw_resume(db, pc) -> m.RawResume | None:
    candidate = persistence.get_candidate(db, pc.candidate_id)
    return db.get(m.RawResume, candidate.raw_resume_id) if candidate and candidate.raw_resume_id else None


@bp.route("/posizioni/<int:position_id>/candidati/<int:pc_id>/preselezione", methods=["POST"])
@access_required
def preselection_review(db, actor, position_id, pc_id):
    """A manager may disagree with the AI interpretation, never erase evidence."""
    position = _position(db, actor, position_id, edit=True)
    pc = _pc(db, position, pc_id)
    if preselect.latest_profile(db, pc.id) is None:
        abort(404)
    review = request.form.get("review")
    reason = (request.form.get("reason") or "").strip()
    if review not in ("AGREED", "REVISED", "FOLLOW_UP") or len(reason) < 12:
        flash("Choose a management assessment and explain your reason (at least 12 characters).")
    else:
        ps.log_event(db, position_id=position.id, position_candidate_id=pc.id,
                     kind="AI_PRESELECTION_REVIEW", actor_id=actor.id, actor_name=actor.name,
                     detail=f"{review}: {reason[:1900]}")
        db.commit()
        flash("Manager review saved. The original AI evidence remains unchanged.")
    return redirect(url_for(".candidate_detail", position_id=position.id, pc_id=pc.id) + "#preselezione")


@bp.route("/posizioni/<int:position_id>/candidati/<int:pc_id>/cv-originale")
@access_required
def candidate_original(db, actor, position_id, pc_id):
    raw = _raw_resume(db, _pc(db, _position(db, actor, position_id), pc_id))
    data = _cfg.documents.read(raw.storage_path) if raw else None
    if data is None:
        abort(404)
    name = raw.original_filename or "cv"
    return send_file(io.BytesIO(data), mimetype=mimetypes.guess_type(name)[0] or "application/octet-stream",
                     download_name=name, as_attachment=False)


@bp.route("/posizioni/<int:position_id>/candidati/<int:pc_id>/testo")
@access_required
def candidate_text(db, actor, position_id, pc_id):
    position = _position(db, actor, position_id)
    pc = _pc(db, position, pc_id)
    raw = _raw_resume(db, pc)
    return render_template("workspace/cv_text.html", actor=actor, position=position, pc=pc,
                           candidate=persistence.get_candidate(db, pc.candidate_id),
                           text=raw.raw_text if raw else "", highlight=request.args.get("q", ""))


@bp.route("/posizioni/<int:position_id>/confronto")
@access_required
def compare(db, actor, position_id):
    position = _position(db, actor, position_id)
    pcs = [_pc(db, position, int(x)) for x in request.args.getlist("pc_id") if x.isdigit()]
    if len(pcs) < 2:
        flash("Select at least two candidates to compare.")
        return _position_redirect(position, "valutazione")
    return render_template("workspace/compare.html", actor=actor, position=position, data=engine.comparison(db, position, pcs[:6]))


@bp.route("/posizioni/<int:position_id>/candidati/<int:pc_id>/prova-pratica", methods=["POST"])
@access_required
def record_practical_test(db, actor, position_id, pc_id):
    position = _position(db, actor, position_id, edit=True)
    pc = _pc(db, position, pc_id)
    back = url_for(".candidate_detail", position_id=position.id, pc_id=pc.id) + "#prova-pratica"
    values, error = practical_test.validate(
        test_date=request.form.get("test_date"), evaluator=request.form.get("evaluator"),
        result=request.form.get("result"), menu_faq_ok=request.form.get("menu_faq_ok") == "1",
        note=request.form.get("note"), today=datetime.now(ZoneInfo(position.timezone)).date())
    if error:
        flash(error, "error")
        return redirect(back)
    name = _first_name(db, pc) or "Candidate"
    practical_test.record(db, position=position, pc=pc, actor=actor, values=values, candidate_name=name)
    db.commit()
    flash(f"Practical selection test recorded for {name}: {practical_test.RESULT_LABELS[values['result']]}.")
    return redirect(back)


@bp.route("/posizioni/<int:position_id>/decisioni", methods=["POST"])
@access_required
def record_decision(db, actor, position_id):
    position = _position(db, actor, position_id, edit=True)
    decision = request.form.get("decision")
    reason = request.form.get("reason") or None
    note = (request.form.get("note") or "").strip() or None
    pc_ids = [int(x) for x in request.form.getlist("pc_id") if x.isdigit()]
    quick = request.form.get("quick", "")  # "<pc_id>:<decision>" from a card button
    if ":" in quick and quick.split(":", 1)[0].isdigit():
        pc_ids, decision = [int(quick.split(":", 1)[0])], quick.split(":", 1)[1]
    back = _safe_back(request.form.get("back"), url_for(".position_detail", position_id=position.id))
    if decision not in ps.MANAGER_DECISIONS or not pc_ids:
        # Hired is recorded only by Confirm hire in Training (HIRE_FLOW_001).
        flash("Choose a decision and at least one candidate.")
        return redirect(back)
    if decision == ps.D_NOT_SELECTED and (reason not in ps.NOT_SELECTED_REASONS or (reason == "OTHER" and not note)):
        flash("For “Not selected”, choose a reason (and add a note for “Other”).")
        return redirect(back)
    if decision == ps.D_TRAINING and hire_setup.missing(db, position):
        # The site and the planned role travel with the person to Training, the Registry and Clover (HIRE_FLOW_001).
        flash("Send to Training needs the site and the planned role of the position. Complete them once, below.", "error")
        return redirect(back)
    if decision == ps.D_TRAINING:
        # Practical selection test first (Pino, 20 and 23 Nov 2026). Nothing is recorded if anyone lacks it.
        missing = [_first_name(db, _pc(db, position, i)) or "Candidate" for i in pc_ids
                   if not practical_test.approved(db, i)]
        if missing:
            flash("Send to Training needs an approved practical selection test first (with Menu and FAQs "
                  f"demonstrated). Not yet approved: {', '.join(missing)}.", "error")
            return redirect(back)
    for pc_id in pc_ids:
        _record_decision(db, actor, position, _pc(db, position, pc_id), decision, reason, note)
    db.commit()
    flash(f"Decision recorded for {len(pc_ids)} candidate(s).")
    # Not selected: a kind email after a 2-hour grace period; any other decision cancels one still waiting.
    queued = not_selected_email.after_decisions(db, pc_ids, decision, reason, actor.id)
    if queued:
        flash(f"{queued} candidate(s) will get a polite Not selected email in 2 hours. "
              "Change the decision before then and the email is cancelled.")
    if decision == ps.D_TRAINING:
        # The decision is saved first; Training never blocks or undoes it. Each step has its own outcome.
        for pc_id in pc_ids:
            status, message, data = training_invite.request_invite(
                _cfg.rfone_web_base_url(), position_candidate_id=pc_id, actor_account_id=actor.id)
            name = _first_name(db, _pc(db, position, pc_id)) or "Candidate"
            for text, ok in training_invite.step_messages(status, message, data):
                flash(f"{name}: {text}", "message" if ok else "error")
    return redirect(back)


@bp.route("/posizioni/<int:position_id>/sede-ruolo", methods=["POST"])
@access_required
def position_hire_setup(db, actor, position_id):
    """HIRE_FLOW_001: the site and the planned role of the hire, completed once on the position."""
    position = _position(db, actor, position_id, edit=True)
    back = _safe_back(request.form.get("back"), url_for(".position_detail", position_id=position.id))
    try:
        hire_setup.save(db, position, restaurant_id=request.form.get("restaurant_id", type=int),
                        role_id=request.form.get("planned_role_id", type=int))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(back)
    site, role = hire_setup.labels(db, position)
    ps.log_event(db, position_id=position.id, kind="HIRE_SETUP", actor_id=actor.id, actor_name=actor.name,
                 detail=f"Site and planned role of the hire: {site}, {role}")
    db.commit()
    flash(f"Saved: site {site}, planned role {role}.")
    return redirect(back)


# ---------------------------------------------------------------------------
# 4. ORGANIZE INTERVIEWS (internal calendar, no external integration)
# ---------------------------------------------------------------------------

def _conflicts(db, position: ps.Position, starts_at: datetime, duration: int, exclude_id: int | None = None) -> list:
    """Confirmed appointments of the same manager overlapping the slot."""
    ends_at = starts_at + timedelta(minutes=duration)
    positions = db.scalars(select(ps.Position.id).where(ps.Position.manager_account_id == position.manager_account_id)).all()
    pcs = db.scalars(select(ps.PositionCandidate.id).where(ps.PositionCandidate.position_id.in_(positions))).all()
    return [a for a in _appointments(db, list(pcs)) if a.id != exclude_id
            and a.starts_at < ends_at and starts_at < a.starts_at + timedelta(minutes=a.duration_min)]


def _book(db, position, pc, *, kind, starts_at, duration, place, note, booked_by, actor_id, actor_name) -> ps.Appointment:
    appointment = ps.Appointment(position_candidate_id=pc.id, kind=kind, starts_at=starts_at, duration_min=duration,
                                 place=place, note=note, booked_by=booked_by, created_by_account_id=actor_id)
    db.add(appointment)
    db.flush()
    candidate = persistence.get_candidate(db, pc.candidate_id)
    ps.log_event(db, position_id=position.id, position_candidate_id=pc.id, kind="INTERVIEW", actor_id=actor_id,
                 actor_name=actor_name,
                 detail=f"Interview {ps.KIND_LABELS[kind].lower()} with {candidate.full_name or pc.declared_name or 'candidate'}: "
                        f"{_local(starts_at, position.timezone)}" + (f", {place}" if place else ""))
    return appointment


def _deliveries(db, pc):
    from . import interview_email
    return interview_email.deliveries(db, pc)


@bp.route("/posizioni/<int:position_id>/candidati/<int:pc_id>/colloquio", methods=["POST"])
@access_required
def interview_book(db, actor, position_id, pc_id):
    position = _position(db, actor, position_id, edit=True)
    pc = _pc(db, position, pc_id)
    back = url_for(".candidate_detail", position_id=position.id, pc_id=pc.id) + "#colloquio"
    kind = request.form.get("kind")
    duration = request.form.get("duration", type=int) or 30
    place = (request.form.get("place") or "").strip() or None
    if kind not in ps.KIND_LABELS:
        flash("Choose a phone or in-person interview.")
        return redirect(back)
    if request.form.get("mode") == "offer":
        if request.form.getlist("slot_date"):
            pairs = zip(request.form.getlist("slot_date"), request.form.getlist("slot_time"))
            raw = [(d, h) for d, h in pairs if (d or "").strip()]
        else:
            raw = [(v, None) for v in request.form.getlist("slot") if v]
        parsed = [_to_utc(d, position.timezone, h) for d, h in raw]
        slots = sorted({s for s in parsed if s and s > ps.utcnow()})
        if not slots:
            flash("Enter at least one future time to propose: date as MM/DD/YY (for example 12/07/26) and pick a time.")
            return redirect(back)
        offer = ps.SlotOffer(position_candidate_id=pc.id, kind=kind, duration_min=duration, place=place,
                             slots_json=json.dumps([s.isoformat(timespec="minutes") for s in slots]),
                             created_by_account_id=actor.id)
        db.add(offer)
        db.flush()
        link = external_url("careers.slot_page", token=offer.token)
        _draft_message(db, actor, position, pc, "SLOTS", facts=link)
        ps.log_event(db, position_id=position.id, position_candidate_id=pc.id, kind="INTERVIEW", actor_id=actor.id,
                     actor_name=actor.name, detail=f"Proposed {len(slots)} times for " + {ps.K_PHONE: "a phone", ps.K_IN_PERSON: "an in-person"}[kind] + " interview")
        flash("Times proposed. The message with the link is ready for approval below.")
    else:
        if "starts_at_date" in request.form:
            starts_at = _to_utc(request.form.get("starts_at_date"), position.timezone, request.form.get("starts_at_time"))
        else:
            starts_at = _to_utc(request.form.get("starts_at", ""), position.timezone)
        if starts_at is None:
            flash("Enter the interview date as MM/DD/YY (for example 12/07/26) and pick a time.")
            return redirect(back)
        clash = _conflicts(db, position, starts_at, duration)
        appointment = _book(db, position, pc, kind=kind, starts_at=starts_at, duration=duration, place=place,
                            note=(request.form.get("note") or "").strip() or None, booked_by="MANAGER",
                            actor_id=actor.id, actor_name=actor.name)
        if clash:
            flash(f"Warning: overlaps with {len(clash)} scheduled interview(s).")
        facts = {ps.K_PHONE: "a phone", ps.K_IN_PERSON: "an in-person"}[kind] + " interview"
        facts += f" on {_local(appointment.starts_at, position.timezone, '%A, %B %d at %I:%M %p')}"
        if place:
            facts += f" ({place})"
        _draft_message(db, actor, position, pc, "INVITE", facts=facts)
        from . import interview_email
        interview_email.booking_copy(db, position, pc, appointment, booked_by=actor.name, also_account_id=actor.id)
        flash("Interview booked. The invitation is ready for approval below.")
    db.commit()
    return redirect(back)


@bp.route("/posizioni/<int:position_id>/colloqui/<int:appointment_id>/annulla", methods=["POST"])
@access_required
def interview_cancel(db, actor, position_id, appointment_id):
    position = _position(db, actor, position_id, edit=True)
    appointment = db.get(ps.Appointment, appointment_id)
    if appointment is None:
        abort(404)
    pc = _pc(db, position, appointment.position_candidate_id)
    if appointment.status != 'CANCELLED':
        _draft_message(db, actor, position, pc, 'CANCEL',
            facts='on ' + _local(appointment.starts_at, position.timezone, '%A, %B %d at %I:%M %p') + f' ({position.timezone})')
        flash('Appointment cancelled. The notification is ready for approval and sending.')
    appointment.status = "CANCELLED"
    ps.log_event(db, position_id=position.id, position_candidate_id=pc.id, kind="INTERVIEW", actor_id=actor.id,
                 actor_name=actor.name, detail=f"Interview on {_local(appointment.starts_at, position.timezone)} cancelled")
    db.commit()
    return redirect(_safe_back(request.form.get("back"), url_for(".position_detail", position_id=position.id, tab="colloqui")))


# ---------------------------------------------------------------------------
# 5. DECIDE — manager-approved messages and queued RMAED delivery
# ---------------------------------------------------------------------------

@bp.route("/posizioni/<int:position_id>/candidati/<int:pc_id>/messaggi", methods=["POST"])
@access_required
def message_new(db, actor, position_id, pc_id):
    position = _position(db, actor, position_id, edit=True)
    pc = _pc(db, position, pc_id)
    kind = request.form.get("kind")
    if kind in ps.MESSAGE_KINDS and kind != "SLOTS":
        _draft_message(db, actor, position, pc, kind)
        db.commit()
    return redirect(url_for(".candidate_detail", position_id=position.id, pc_id=pc.id) + "#comunicazioni")


@bp.route("/posizioni/<int:position_id>/messaggi/<int:message_id>", methods=["POST"])
@access_required
def message_update(db, actor, position_id, message_id):
    position = _position(db, actor, position_id, edit=True)
    message = db.scalars(select(ps.Message).where(ps.Message.id == message_id).with_for_update()).first()
    if message is None:
        abort(404)
    pc = _pc(db, position, message.position_candidate_id)
    if request.form.get("action") == "delete" and message.status == "DRAFT":
        db.delete(message)
    elif message.status == "DRAFT" and request.form.get('action') in ('approve', 'send'):
        if len(request.form.get('body') or message.body) > 16000:
            flash('The message can contain up to 16000 characters.')
            return redirect(url_for('.candidate_detail', position_id=position.id, pc_id=pc.id) + '#comunicazioni')
        message.body = (request.form.get("body") or "").strip() or message.body
        message.status, message.approved_by_name, message.approved_at = "APPROVED", actor.name, ps.utcnow()
        ps.log_event(db, position_id=position.id, position_candidate_id=pc.id, kind="MESSAGE", actor_id=actor.id,
                     actor_name=actor.name, detail=f"Message approved: {ps.MESSAGE_KINDS[message.kind]}")
    if request.form.get('action') == 'send' and message.status == 'APPROVED':
        try:
            from . import interview_email
            queued = interview_email.send_message(db, position, pc, message)
            if not interview_email.central():
                fresh, route = queued.status == 'QUEUED', 'through RMAED.it'
            else:
                fresh, route = queued.fresh, 'from rfone@romesflavours.com'
            flash(f'Email queued for delivery {route}.' if fresh else
                  'A delivery is already recorded for this message: ' + mail_delivery.STATUS_LABELS[queued.status])
        except ValueError as exc:
            flash(str(exc))
    db.commit()
    return redirect(url_for(".candidate_detail", position_id=position.id, pc_id=pc.id) + "#comunicazioni")


@bp.route('/posizioni/<int:position_id>/candidati/<int:pc_id>/email/<int:delivery_id>/riprova', methods=['POST'])
@access_required
def delivery_retry(db, actor, position_id, pc_id, delivery_id):
    position = _position(db, actor, position_id, edit=True)
    pc = _pc(db, position, pc_id)
    row = db.scalars(select(mail_delivery.EmailOutbox).where(mail_delivery.EmailOutbox.id == delivery_id,
        mail_delivery.EmailOutbox.position_candidate_id == pc.id).with_for_update()).first()
    if row is None:
        abort(404)
    if row.status == 'UNKNOWN' and request.form.get('confirm_retry') != '1':
        flash('Check the previous delivery outcome before retrying.')
    elif mail_delivery.retry(row):
        ps.log_event(db, position_id=position.id, position_candidate_id=pc.id, kind='MESSAGE',
            actor_id=actor.id, actor_name=actor.name, detail=f'Email retry requested {row.id}')
        db.commit()
        flash('Email queued again.')
    return redirect(url_for('.candidate_detail', position_id=position.id, pc_id=pc.id) + '#comunicazioni')


@bp.errorhandler(403)
def _forbidden(_):
    return render_template("workspace/message.html", title="Access denied",
                           text="Your Selection role does not allow this action."), 403


@bp.errorhandler(404)
def _not_found(_):
    return render_template("workspace/message.html", title="Not found", text="The requested page does not exist."), 404
