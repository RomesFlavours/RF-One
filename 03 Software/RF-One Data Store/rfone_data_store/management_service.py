"""MyRF personal projections and non-project commitments. No side effects outside the shared DB."""
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from . import models as m, employee_directory as directory, organizational_responsibility_service as org
from . import attention_service, rfone_web_session as access
from .projects import service as projects

ZONE = ZoneInfo("America/New_York")
OPEN = ("ASSIGNED", "IN_PROGRESS", "WAITING", "BLOCKED")
PRIORITIES = ("HIGH", "NORMAL", "LOW")


def today():
    return datetime.now(ZONE).date()


def person_id(db, account):
    try:
        return directory.context_person_id(db, "RFONE_ACCOUNT", account.id)
    except ValueError:
        return None


def person_name(db, employee_id):
    person = db.get(m.Employee, directory.resolve_employee_id(db, employee_id))
    return (person.display_name or "Unnamed person") if person else "Unlinked person"


def participants(db):
    """Only active, explicitly enabled personal accounts with a Registry link."""
    result = {}
    for account in db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.status == "ACTIVE")):
        if not access.account_may_use_domain_item(db, account, "MANAGEMENT", "personal"):
            continue
        try:
            pid = person_id(db, account)
        except ValueError:
            continue
        if pid and db.get(m.Employee, pid) is not None and directory.employee_is_active(db.get(m.Employee, pid), []):
            result[pid] = person_name(db, pid)
    return dict(sorted(result.items(), key=lambda item: item[1].casefold()))


def actor_person(db, identity):
    if identity is None or not identity.is_active or identity.kind != "HUMAN_USER":
        return None
    try:
        return directory.context_person_id(db, "ACTING_IDENTITY", identity.id)
    except ValueError:
        return None


def own_identities(db, account):
    pid = person_id(db, account)
    if pid is None:
        return []
    return [actor for actor in db.scalars(select(m.ActingIdentity).where(m.ActingIdentity.is_active))
            if actor_person(db, actor) == pid]


def scope_label(db, scope):
    for kind, model, attr in (("RESTAURANT", m.Restaurant, "name"), ("OPERATIONAL_UNIT", m.Location, "name"),
                              ("LEGAL_ENTITY", m.LegalEntity, "legal_name")):
        if scope.scope_type == kind and scope.scope_id:
            item = db.get(model, scope.scope_id)
            if item:
                return f"{kind.replace('_',' ').title()}: {getattr(item, attr)}"
    return scope.scope_type + (f": {scope.scope_key or scope.scope_id}" if scope.scope_key or scope.scope_id else "")


def role_rows(db, account=None):
    """Read-only Organization projection. Directory view exposes only summary fields."""
    identities = {a.id for a in own_identities(db, account)} if account else None
    result = []
    now = datetime.now(UTC)
    for pos in db.scalars(select(m.Position).where(m.Position.is_active).order_by(m.Position.name)):
        A = m.PositionAssignment
        occupants = [a.acting_identity for a in db.scalars(select(A).where(A.position_id == pos.id,
            A.valid_from <= now, (A.valid_to.is_(None)) | (A.valid_to > now)))]
        occupant = occupants[0] if len(occupants) == 1 else None
        coverage = org.resolve_active_coverage(db, position=pos, now=now)
        covered_by = None
        if coverage:
            covered_by = coverage.delegate_acting_identity or (
                org.resolve_current_occupant(db, position=coverage.delegate_position, now=now)
                if coverage.delegate_position else None)
        if identities is not None and not any(a and a.id in identities for a in (*occupants, covered_by)):
            continue
        owned = list(db.scalars(select(m.ProcessOwnership).where(m.ProcessOwnership.position_id == pos.id)))
        backups = list(db.scalars(select(m.PositionBackup).where(m.PositionBackup.covered_position_id == pos.id,
                                                              m.PositionBackup.is_active)))
        result.append(dict(id=pos.id, name=pos.name, description=pos.description,
                           occupant=", ".join(a.display_name for a in occupants) if occupants else "Vacant",
                           coverage=covered_by.display_name if covered_by else None,
                           processes=[f"{o.domain} / {o.process_name}" + (f" / {o.phase}" if o.phase else "") for o in owned],
                           scopes=[scope_label(db, s) for s in pos.scopes],
                           backups=[db.get(m.Position, b.backup_position_id).name for b in backups]))
    return result


def personal_attention(db, account):
    unique = {}
    for identity in own_identities(db, account):
        for item in attention_service.list_attention_for_identity(db, identity=identity):
            unique[item.id] = item
    return sorted(unique.values(), key=lambda it: (("CRITICAL","HIGH","MEDIUM","LOW").index(it.priority), it.id))


def personal_projects(db, account, *, closed=False):
    pid = person_id(db, account)
    if pid is None:
        return []
    stmt = (select(m.ProjectTask, m.Project, m.ProjectResponsible)
        .join(m.ProjectChapter, m.ProjectTask.chapter_id == m.ProjectChapter.id)
        .join(m.Project, m.ProjectChapter.project_id == m.Project.id)
        .join(m.ProjectResponsible, m.ProjectTask.responsible_id == m.ProjectResponsible.id)
        .order_by(m.ProjectTask.planned_start_date, m.ProjectTask.id))
    rows = db.execute(stmt if closed else stmt.where(m.ProjectTask.percent_complete < 100)).all()
    return [(task, project, projects.planned_end(task.planned_start_date, task.planned_duration_days))
            for task, project, responsible in rows
            if directory.context_person_id(db, "PROJECT_RESPONSIBLE", responsible.id) == pid]


def activity_rows(db, account=None, *, closed=False):
    pid = person_id(db, account) if account else None
    if account and pid is None:
        return []
    stmt = select(m.ManagementActivity).order_by(m.ManagementActivity.due_date, m.ManagementActivity.id)
    if not closed:
        stmt = stmt.where(m.ManagementActivity.status.in_(OPEN))
    rows = list(db.scalars(stmt))
    return [r for r in rows if account is None or directory.resolve_employee_id(db, r.owner_employee_id) == pid]


def _event(db, activity, actor, action, **detail):
    db.add(m.ManagementActivityEvent(activity_id=activity.id, actor_account_id=actor,
                                    action=action, detail=detail))


def required(value, label, limit=4000):
    value = (value or "").strip()
    if not value or len(value) > limit:
        raise ValueError(f"{label} is required (maximum {limit} characters).")
    return value


def parse_date(value, label, optional=False):
    if optional and not value:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"Valid {label} required.") from None


def optional_reference(form):
    value = (form.get("reference") or "").strip()
    return required(value, "Reference") if value else None


def create_activity(db, actor, form):
    try:
        pid = int(form.get("owner_employee_id", ""))
    except ValueError:
        raise ValueError("Select a responsible person.") from None
    if pid not in participants(db):
        raise ValueError("Select a person with confirmed Registry identity and Personal access.")
    due = parse_date(form.get("due_date"), "due date")
    scheduled = parse_date(form.get("scheduled_date"), "scheduled date", optional=True)
    checkpoint = parse_date(form.get("checkpoint_date"), "checkpoint", optional=True)
    if checkpoint and checkpoint > due:
        raise ValueError("Checkpoint cannot follow the due date.")
    priority = form.get("priority", "NORMAL")
    if priority not in PRIORITIES:
        raise ValueError("Invalid priority.")
    activity = m.ManagementActivity(owner_employee_id=pid, title=required(form.get("title"), "Title", 200),
        expected_result=required(form.get("expected_result"), "Expected result"),
        verification=required(form.get("verification"), "Verification criterion"), reference=optional_reference(form), priority=priority,
        due_date=due, scheduled_date=scheduled, checkpoint_date=checkpoint, next_action=required(form.get("next_action"), "Next action"),
        status="ASSIGNED", created_by_account_id=actor.id)
    db.add(activity)
    db.flush()
    _event(db, activity, actor.id, "ASSIGNED", owner=pid, due=str(due), scheduled=str(scheduled) if scheduled else None)
    return activity


def create_routine(db, actor, form):
    try:
        ownership = db.get(m.ProcessOwnership, int(form.get("ownership_id", "")))
        interval = int(form.get("interval_days", ""))
    except ValueError:
        raise ValueError("Select a process and frequency.") from None
    if not ownership or not ownership.position.is_active or interval not in (1, 7):
        raise ValueError("An active process owner and daily or weekly frequency are required.")
    start = parse_date(form.get("start_date"), "start date")
    if start < today():
        raise ValueError("Start date cannot be before today.")
    routine = m.ManagementRoutine(ownership_id=ownership.id,
        title=required(form.get("title"), "Title", 200), expected_result=required(form.get("expected_result"), "Expected result"),
        verification=required(form.get("verification"), "Verification criterion"),
        reference=optional_reference(form), interval_days=interval, start_date=start, next_due_date=start, active=True, created_by_account_id=actor.id)
    db.add(routine)
    db.flush()
    return routine


def strict_routine_identity(db, position, at):
    # Preserve Organization precedence, but never pick a winner on overlap.
    C, A = m.PositionTemporaryCoverage, m.PositionAssignment
    cover = list(db.scalars(select(C).where(C.covered_position_id == position.id,
        C.valid_from <= at, (C.valid_to.is_(None)) | (C.valid_to > at),
        (C.revoked_at.is_(None)) | (C.revoked_at > at))))
    if len(cover) > 1:
        return None, "Overlapping temporary coverages"
    if cover:
        if cover[0].delegate_acting_identity_id:
            return cover[0].delegate_acting_identity, None
        position = cover[0].delegate_position
    if not position or not position.is_active:
        return None, "Inactive or missing position"
    assignments = list(db.scalars(select(A).where(A.position_id == position.id,
        A.valid_from <= at, (A.valid_to.is_(None)) | (A.valid_to > at))))
    if len(assignments) != 1:
        return None, "Overlapping occupants" if assignments else "Vacant position"
    return assignments[0].acting_identity, None


def generate_due(db, now=None):
    """Idempotent catch-up. Lock rules in Postgres; unique occurrence on all engines.
    A missed day's owner is resolved at that day's end, not today's owner.
    Unresolved occurrence remains pending, visible to Control; never silently lost.
    """
    now = now or datetime.now(UTC)
    day = now.astimezone(ZONE).date()
    gaps = []
    eligible = participants(db)
    for rule in db.scalars(select(m.ManagementRoutine).where(m.ManagementRoutine.active,
                                m.ManagementRoutine.next_due_date <= day).order_by(m.ManagementRoutine.id).with_for_update()):
        ownership = db.get(m.ProcessOwnership, rule.ownership_id)
        if not ownership or not ownership.position.is_active:
            gaps.append((rule.title, "Inactive or missing process owner"))
            continue
        for _ in range(366):
            due = rule.next_due_date
            if due > day:
                break
            as_of = now if due == day else datetime.combine(due, time.max, ZONE).astimezone(UTC)
            identity, reason = strict_routine_identity(db, ownership.position, as_of)
            try:
                pid = actor_person(db, identity)
            except ValueError:
                pid = None
            if not pid or pid not in eligible:
                gaps.append((rule.title, f"{reason or 'No confirmed eligible occupant'} for {due}"))
                break
            existing = db.scalar(select(m.ManagementActivity.id).where(m.ManagementActivity.routine_id == rule.id,
                                                                      m.ManagementActivity.due_date == due))
            if not existing:
                try:
                    with db.begin_nested():
                        row = m.ManagementActivity(owner_employee_id=pid, routine_id=rule.id, title=rule.title,
                            expected_result=rule.expected_result, verification=rule.verification, reference=rule.reference,
                            priority="NORMAL", due_date=due, next_action=rule.expected_result, status="ASSIGNED")
                        db.add(row)
                        db.flush()
                        _event(db, row, None, "GENERATED", due=str(due), owner=pid)
                except IntegrityError:
                    # Only tolerate a concurrently created identical occurrence.
                    if not db.scalar(select(m.ManagementActivity.id).where(m.ManagementActivity.routine_id == rule.id,
                                                                         m.ManagementActivity.due_date == due)):
                        raise
            rule.next_due_date = due + timedelta(days=rule.interval_days)
        else:
            if rule.next_due_date <= day:
                gaps.append((rule.title, "Catch-up batch pending"))
    return gaps


def set_activity_schedule(db, activity, actor, raw_date):
    """Rescheduling must not accept, close or complete the work."""
    if directory.resolve_employee_id(db, activity.owner_employee_id) != person_id(db, actor):
        raise PermissionError("Not your activity.")
    if activity.status not in OPEN:
        raise ValueError("Closed activities cannot be rescheduled.")
    scheduled = parse_date(raw_date, "scheduled date", optional=True)
    prior = activity.scheduled_date
    if prior != scheduled:
        activity.scheduled_date = scheduled
        _event(db, activity, actor.id, "RESCHEDULED",
               previous=str(prior) if prior else None,
               scheduled=str(scheduled) if scheduled else None)


def update_activity(db, activity, actor, form):
    if directory.resolve_employee_id(db, activity.owner_employee_id) != person_id(db, actor):
        raise PermissionError("Not your activity.")
    if activity.status not in OPEN:
        raise ValueError("Closed activities cannot be changed.")
    target = form.get("status", "")
    if target not in ("IN_PROGRESS", "WAITING", "BLOCKED", "DONE"):
        raise ValueError("Invalid activity status.")
    prior = activity.status
    before = dict(status=prior, next_action=activity.next_action, evidence=activity.evidence,
                  scheduled=str(activity.scheduled_date) if activity.scheduled_date else None,
                  followup=str(activity.followup_date) if activity.followup_date else None)
    next_action = (form.get("next_action") or "").strip()
    followup = parse_date(form.get("followup_date"), "follow-up date", optional=True)
    scheduled = parse_date(form.get("scheduled_date"), "scheduled date", optional=True) if "scheduled_date" in form else activity.scheduled_date
    evidence = (form.get("evidence") or "").strip()
    if target in ("WAITING", "BLOCKED"):
        required(next_action, "Next action")
        required(evidence, "Reason and actions taken")
        if followup is None:
            raise ValueError("A follow-up date is required when waiting or blocked.")
    if target == "DONE":
        required(evidence, "Observed result / verification evidence")
    if target == "IN_PROGRESS":
        required(next_action, "Next action")
    if len(evidence) > 4000 or len(next_action) > 4000:
        raise ValueError("Update is too long.")
    now = datetime.now(UTC)
    activity.accepted_at = activity.accepted_at or now
    if target == "BLOCKED":
        activity.blocked_at = activity.blocked_at or now
    if target == "DONE":
        activity.completed_at = now
    activity.status = target
    activity.next_action = next_action
    activity.scheduled_date = scheduled
    activity.followup_date = followup if target in ("WAITING", "BLOCKED") else None
    activity.evidence = evidence or None
    if target == "BLOCKED":
        # Shared Attention is the single routing authority. The control
        # process must be configured in the existing Organization module.
        ref = f"management-activity:{activity.id}"
        item = db.scalar(select(m.AttentionItem).where(m.AttentionItem.source_domain == "MANAGEMENT",
            m.AttentionItem.source_reference == ref, m.AttentionItem.status.in_(("OPEN","ACKNOWLEDGED"))))
        if item is None:
            item = attention_service.create_attention(db, source_domain="MANAGEMENT",
                source_process_name="Management Control", source_reference=ref,
                reason=f"Blocked activity: {activity.title}", priority="HIGH",
                proposed_action="Review blocked commitment in Management Control.")
        attention_service.route_attention(db, item=item)
    elif prior == "BLOCKED":
        identities = own_identities(db, actor)
        if len(identities) == 1:
            for item in db.scalars(select(m.AttentionItem).where(m.AttentionItem.source_domain == "MANAGEMENT",
                m.AttentionItem.source_reference == f"management-activity:{activity.id}",
                m.AttentionItem.status.in_(("OPEN","ACKNOWLEDGED")))):
                attention_service.resolve_attention(db, item=item, by=identities[0])
    _event(db, activity, actor.id, target, previous=prior, before=before,
           authority="Confirmed owner", acting_identity_ids=[a.id for a in own_identities(db, actor)], next_action=next_action,
           followup=str(followup) if followup else None, scheduled=str(scheduled) if scheduled else None, evidence=evidence,
           before_deadline=(today() <= activity.due_date) if target == "BLOCKED" else None)


def verify_activity(db, activity, actor):
    if activity.status != "DONE" or activity.verified_at:
        raise ValueError("Only unverified completed activities may be verified.")
    if person_id(db, actor) is None:
        raise ValueError("Verification requires a confirmed Registry identity.")
    if person_id(db, actor) == directory.resolve_employee_id(db, activity.owner_employee_id):
        raise ValueError("Independent control cannot verify its own work.")
    activity.verified_at = datetime.now(UTC)
    activity.verified_by_account_id = actor.id
    _event(db, activity, actor.id, "VERIFIED")


def team_summary(db):
    names = participants(db)
    counts = {i: dict(name=name, open=0, late=0, blocked=0, projects=0) for i, name in names.items()}
    for row in activity_rows(db):
        pid = directory.resolve_employee_id(db, row.owner_employee_id)
        item = counts.setdefault(pid, dict(name=person_name(db,pid), open=0, late=0, blocked=0, projects=0))
        item["open"] += 1
        item["late"] += int(row.due_date < today())
        item["blocked"] += int(row.status == "BLOCKED")
    for task in db.scalars(select(m.ProjectTask).where(m.ProjectTask.percent_complete < 100)):
        pid = directory.context_person_id(db,"PROJECT_RESPONSIBLE",task.responsible_id)
        if pid in counts:
            counts[pid]["projects"] += 1
    return list(counts.values())


def control_projects(db):
    rows = db.execute(select(m.ProjectTask, m.Project, m.ProjectResponsible)
        .join(m.ProjectChapter, m.ProjectTask.chapter_id == m.ProjectChapter.id)
        .join(m.Project, m.ProjectChapter.project_id == m.Project.id)
        .outerjoin(m.ProjectResponsible, m.ProjectTask.responsible_id == m.ProjectResponsible.id)
        .order_by(m.Project.name, m.ProjectTask.planned_start_date)).all()
    return [(task, project, responsible.name if responsible else "Unassigned",
             projects.planned_end(task.planned_start_date, task.planned_duration_days))
            for task, project, responsible in rows]
