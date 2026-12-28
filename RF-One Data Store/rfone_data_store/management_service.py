"""MyRF personal projections and non-project commitments. No side effects outside the shared DB."""
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from . import models as m, employee_directory as directory, organizational_responsibility_service as org
from . import attention_service, acting_identity_service, rfone_web_session as access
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
        if pid and db.get(m.Employee, pid) is not None and (account.is_owner or directory.employee_is_active(db.get(m.Employee, pid), [])):
            result[pid] = person_name(db, pid)
    return dict(sorted(result.items(), key=lambda item: item[1].casefold()))


def actor_person(db, identity):
    if identity is None or not identity.is_active or identity.kind != "HUMAN_USER":
        return None
    try:
        return directory.context_person_id(db, "ACTING_IDENTITY", identity.id)
    except ValueError:
        return None


def identity_people(db):
    """Resolve the existing confirmed links in bulk; conflicts fail closed."""
    from collections import defaultdict
    links = defaultdict(set)
    graph = defaultdict(set)
    aliases = dict(db.execute(select(m.EmployeeIdentityAlias.employee_id, m.EmployeeIdentityAlias.canonical_employee_id)).all())
    for row in db.scalars(select(m.EmployeeContextLink)):
        for kind, attr in (("RFONE_ACCOUNT","rfone_account_id"), ("TRAINING","training_account_id"),
                           ("ACTING_IDENTITY","acting_identity_id"), ("PROJECT_RESPONSIBLE","project_responsible_id")):
            target = getattr(row, attr)
            if target is not None:
                links[(kind,target)].add(aliases.get(row.employee_id,row.employee_id))
    def connect(left,right):
        graph[left].add(right); graph[right].add(left)
    for aid,tid in db.execute(select(m.RFOneTrainingIdentityLink.rfone_account_id,m.RFOneTrainingIdentityLink.training_account_id)):
        connect(("RFONE_ACCOUNT",aid),("TRAINING",tid))
    for tid,aid in db.execute(select(m.TrainingAccount.id,m.TrainingAccount.acting_identity_id).where(m.TrainingAccount.acting_identity_id.is_not(None))):
        connect(("TRAINING",tid),("ACTING_IDENTITY",aid))
    out = {}
    for node in set(links)|set(graph):
        if node in out:
            continue
        seen=set(); people=set(); pending=[node]
        while pending:
            cur=pending.pop()
            if cur in seen: continue
            seen.add(cur); people.update(links[cur]); pending.extend(graph[cur]-seen)
        value=next(iter(people)) if len(people)==1 else None
        out.update((n,value) for n in seen)
    return out


def own_identities(db, account):
    pid = person_id(db, account)
    if pid is None:
        return []
    people=identity_people(db)
    return [a for a in db.scalars(select(m.ActingIdentity).where(m.ActingIdentity.is_active,
        m.ActingIdentity.kind=="HUMAN_USER")) if people.get(("ACTING_IDENTITY",a.id))==pid]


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
    stmt=select(m.Position).where(m.Position.is_active)
    if identities is not None:
        A,C=m.PositionAssignment,m.PositionTemporaryCoverage
        occupied=select(A.position_id).where(A.acting_identity_id.in_(identities), A.valid_from<=now,
            (A.valid_to.is_(None)) | (A.valid_to>now))
        covered=select(C.covered_position_id).where(C.revoked_at.is_(None),C.valid_from<=now,
            (C.valid_to.is_(None)) | (C.valid_to>now),
            (C.delegate_acting_identity_id.in_(identities)) | (C.delegate_position_id.in_(occupied)))
        stmt=stmt.where((m.Position.id.in_(occupied)) | (m.Position.id.in_(covered)))
    for pos in db.scalars(stmt.order_by(m.Position.name)):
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
    keys=[k[1] for k,v in identity_people(db).items() if k[0]=="PROJECT_RESPONSIBLE" and v==pid]
    stmt=stmt.where(m.ProjectResponsible.id.in_(keys))
    rows = db.execute(stmt if closed else stmt.where(m.ProjectTask.percent_complete < 100)).all()
    return [(task, project, projects.planned_end(task.planned_start_date, task.planned_duration_days))
            for task, project, responsible in rows]


def activity_rows(db, account=None, *, closed=False):
    pid = person_id(db, account) if account else None
    if account and pid is None:
        return []
    stmt = select(m.ManagementActivity).order_by(m.ManagementActivity.due_date, m.ManagementActivity.id)
    if not closed:
        stmt = stmt.where(m.ManagementActivity.status.in_(OPEN))
    if account is not None:
        alias_ids=select(m.EmployeeIdentityAlias.employee_id).where(m.EmployeeIdentityAlias.canonical_employee_id==pid)
        stmt=stmt.where((m.ManagementActivity.owner_employee_id==pid) | m.ManagementActivity.owner_employee_id.in_(alias_ids))
    return list(db.scalars(stmt))


def activity_flags(row, day):
    """Presentation facts only; no new escalation, performance or deadline policy."""
    if row.status not in OPEN:
        return []
    flags = []
    if row.status == "BLOCKED":
        flags.append("Blocked")
    if row.due_date < day:
        flags.append("Overdue")
    elif row.due_date == day:
        flags.append("Due today")
    if row.followup_date and row.followup_date <= day and row.status in ("WAITING", "BLOCKED"):
        flags.append("Follow-up overdue" if row.followup_date < day else "Follow-up today")
    if row.checkpoint_date and row.checkpoint_date <= day:
        # No checkpoint completion state exists in the approved pilot.
        flags.append("Checkpoint scheduled" if row.checkpoint_date == day else "Checkpoint date passed")
    return flags


def upcoming_work(activities, project_tasks, limit=10):
    """One chronological list, not two separate lists hiding earlier deadlines."""
    entries = [
        dict(kind="activity", id=row.id, title=row.title, due=row.due_date,
             context="Routine" if row.routine_id else "Assignment",
             status=row.status.replace("_", " ").title(), blocked=row.status == "BLOCKED")
        for row in activities
    ] + [
        dict(kind="project", id=task.id, title=task.title, due=due, context=project.name,
             status=f"{task.percent_complete}%", blocked=False)
        for task, project, due in project_tasks
    ]
    return sorted(entries, key=lambda item: (item["due"], not item["blocked"], item["kind"], item["id"]))[:limit]


def control_queue(activities, project_tasks, day):
    """Actionable summaries are views of existing records; never create Attention."""
    open_rows = [row for row in activities if row.status in OPEN]
    review_rows = [row for row in activities if row.status == "DONE" and row.verification_required and row.verified_at is None]
    flags = {row.id: activity_flags(row, day) for row in open_rows}
    exceptions = [row for row in open_rows if flags[row.id]]
    exceptions.sort(key=lambda row: (row.status != "BLOCKED", row.due_date, row.id))
    overdue_projects = [(task, project, owner, due) for task, project, owner, due in project_tasks
                        if task.percent_complete < 100 and due < day]
    return dict(open_count=len(open_rows), blocked_count=sum(row.status == "BLOCKED" for row in open_rows),
                overdue_count=sum(row.due_date < day for row in open_rows),
                followup_count=sum(row.followup_date is not None and row.followup_date <= day
                                   and row.status in ("WAITING", "BLOCKED") for row in open_rows),
                review_count=len(review_rows), overdue_project_count=len(overdue_projects),
                exceptions=exceptions, review_rows=review_rows, overdue_projects=overdue_projects, flags=flags)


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
    if pid not in manageable_people(db, actor):
        raise ValueError("Select a person in your authorized team.")
    due = parse_date(form.get("due_date"), "due date")
    checkpoint = parse_date(form.get("checkpoint_date"), "checkpoint", optional=True)
    if checkpoint and checkpoint > due:
        raise ValueError("Checkpoint cannot follow the due date.")
    priority = form.get("priority", "NORMAL")
    if priority not in PRIORITIES:
        raise ValueError("Invalid priority.")
    decision_id = form.get("decision_id")
    decision = None
    if decision_id:
        try:
            decision = db.scalar(select(m.ManagementDecision).where(m.ManagementDecision.id==int(decision_id)).with_for_update())
        except (TypeError, ValueError):
            raise ValueError("Select a valid decision.") from None
        if not decision or not (global_control(db,actor) or directory.resolve_employee_id(db,decision.author_employee_id)==person_id(db,actor)):
            raise ValueError("Select a decision you can access.")
    title=required(form.get("title"), "Title", 200)
    if decision and db.scalar(select(m.ManagementActivity.id).where(m.ManagementActivity.decision_id==decision.id,
            m.ManagementActivity.owner_employee_id==pid, m.ManagementActivity.title==title,
            m.ManagementActivity.due_date==due, m.ManagementActivity.status!="CANCELLED")):
        raise ValueError("This follow-up is already assigned.")
    activity = m.ManagementActivity(owner_employee_id=pid, decision_id=decision.id if decision else None, title=title,
        expected_result=required(form.get("expected_result"), "Expected result"),
        verification_required=verification_choice(form), verification=required(form.get("verification"), "Verification criterion"), reference=optional_reference(form), priority=priority,
        due_date=due, checkpoint_date=checkpoint, next_action=required(form.get("next_action"), "Next action"),
        status="ASSIGNED", created_by_account_id=actor.id)
    db.add(activity)
    db.flush()
    _event(db, activity, actor.id, "ASSIGNED", owner=pid, due=str(due), decision_id=activity.decision_id)
    return activity


def create_routine(db, actor, form):
    if not global_control(db, actor):
        raise PermissionError("Global routine control required.")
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
        verification_required=verification_choice(form), verification=required(form.get("verification"), "Verification criterion"),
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
            existing = db.scalar(select(m.ManagementActivity.id).where(m.ManagementActivity.routine_id == rule.id,
                                                                      m.ManagementActivity.due_date == due))
            if existing:
                rule.next_due_date = due + timedelta(days=rule.interval_days)
                continue
            as_of = now if due == day else datetime.combine(due, time.max, ZONE).astimezone(UTC)
            identity, reason = strict_routine_identity(db, ownership.position, as_of)
            try:
                pid = actor_person(db, identity)
            except ValueError:
                pid = None
            if not pid or pid not in eligible:
                message = reason or "No confirmed eligible occupant"
                gap = db.get(m.ManagementRoutineGap, (rule.id, due))
                if gap is None:
                    db.add(m.ManagementRoutineGap(routine_id=rule.id, due_date=due, reason=message))
                    db.flush()
                gaps.append((rule.title, f"{message} for {due}"))
                if due == day:
                    break
                rule.next_due_date = due + timedelta(days=rule.interval_days)
                continue
            existing = db.scalar(select(m.ManagementActivity.id).where(m.ManagementActivity.routine_id == rule.id,
                                                                      m.ManagementActivity.due_date == due))
            if not existing:
                try:
                    with db.begin_nested():
                        row = m.ManagementActivity(owner_employee_id=pid, routine_id=rule.id, title=rule.title,
                            expected_result=rule.expected_result, verification=rule.verification, verification_required=rule.verification_required, reference=rule.reference,
                            priority="NORMAL", due_date=due, next_action=rule.expected_result, status="ASSIGNED")
                        db.add(row)
                        db.flush()
                        system_identity = acting_identity_service.get_or_create_system_identity(db)
                        _event(db, row, None, "GENERATED", due=str(due), owner=pid,
                               acting_identity_id=system_identity.id, authority="Configured recurring process ownership")
                except IntegrityError:
                    # Only tolerate a concurrently created identical occurrence.
                    if not db.scalar(select(m.ManagementActivity.id).where(m.ManagementActivity.routine_id == rule.id,
                                                                         m.ManagementActivity.due_date == due)):
                        raise
            gap = db.get(m.ManagementRoutineGap, (rule.id, due))
            if gap is not None and gap.resolved_at is None:
                gap.resolved_at = now
            rule.next_due_date = due + timedelta(days=rule.interval_days)
        else:
            if rule.next_due_date <= day:
                gaps.append((rule.title, "Catch-up batch pending"))
    return gaps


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
                  followup=str(activity.followup_date) if activity.followup_date else None)
    next_action = (form.get("next_action") or "").strip()
    followup = parse_date(form.get("followup_date"), "follow-up date", optional=True)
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
    activity.followup_date = followup if target in ("WAITING", "BLOCKED") else None
    activity.evidence = evidence or None
    if target == "BLOCKED":
        route_block(db, activity)
    elif prior == "BLOCKED":
        close_block(db, activity, actor)
    _event(db, activity, actor.id, target, previous=prior, before=before,
           authority="Confirmed owner", acting_identity_ids=[a.id for a in own_identities(db, actor)], next_action=next_action,
           followup=str(followup) if followup else None, evidence=evidence,
           before_deadline=(today() <= activity.due_date) if target == "BLOCKED" else None)


def verify_activity(db, activity, actor):
    if activity.status != "DONE" or not activity.verification_required or activity.verified_at:
        raise ValueError("Only unverified completed activities may be verified.")
    assert_manageable(db, actor, activity)
    if person_id(db, actor) is None:
        raise ValueError("Verification requires a confirmed Registry identity.")
    if person_id(db, actor) == directory.resolve_employee_id(db, activity.owner_employee_id):
        raise ValueError("Independent control cannot verify its own work.")
    activity.verified_at = datetime.now(UTC)
    activity.verified_by_account_id = actor.id
    _event(db, activity, actor.id, "VERIFIED")


def reporting_team_person_ids(db, account, *, now=None):
    """Confirmed descendants of the manager's occupied Organization positions.

    Only explicit, active hierarchy links and unambiguous current assignments
    count. Vacant intermediate positions retain their structural descendants;
    an inactive position or overlapping current assignments stop that branch.
    Only explicitly authorized, bounded team delegations confer temporary visibility.
    A missing or ambiguous manager identity grants no team visibility.
    """
    if not access.account_may_use_domain_item(db, account, "MANAGEMENT", "team"):
        return set()
    manager_pid = person_id(db, account)
    identities = own_identities(db, account)
    if manager_pid is None or len(identities) != 1:
        return set()
    manager = db.get(m.Employee, manager_pid)
    if manager is None or not directory.employee_is_active(manager, []):
        return set()
    now = now or datetime.now(UTC)
    active = {p.id: p for p in db.scalars(select(m.Position).where(m.Position.is_active))}
    if not active:
        return set()
    assignments = {}
    for row in db.scalars(select(m.PositionAssignment).where(
            m.PositionAssignment.position_id.in_(active),
            m.PositionAssignment.valid_from <= now,
            (m.PositionAssignment.valid_to.is_(None)) | (m.PositionAssignment.valid_to > now))):
        assignments.setdefault(row.position_id, []).append(row)
    children = {}
    for p in active.values():
        if p.parent_position_id in active:
            children.setdefault(p.parent_position_id, []).append(p.id)
    def acyclic_root(pid):
        seen = set()
        while pid in active:
            if pid in seen:
                return False
            seen.add(pid)
            pid = active[pid].parent_position_id
        return pid is None
    roots = {pid for pid, rows in assignments.items()
             if len(rows) == 1 and rows[0].acting_identity_id == identities[0].id and acyclic_root(pid)}
    # A coverage is not by itself a Management permission. Only a signed,
    # finite coverage explicitly permitting team access, with no overlaps,
    # is considered. Do not chain delegations or widen to other teams.
    C=m.PositionTemporaryCoverage
    coverages={}
    for c in db.scalars(select(C).where(C.covered_position_id.in_(active), C.valid_from<=now,
            (C.valid_to.is_(None)) | (C.valid_to>now), C.revoked_at.is_(None))):
        coverages.setdefault(c.covered_position_id,[]).append(c)
    for pid, rows in coverages.items():
        if len(rows)!=1 or not acyclic_root(pid) or len(assignments.get(pid,[]))>1:
            continue
        c=rows[0]
        if not c.management_team_delegated or c.valid_to is None or not c.granted_by_identity_id:
            continue
        grantor=db.get(m.ActingIdentity,c.granted_by_identity_id)
        if not grantor or not grantor.is_active or grantor.kind!="HUMAN_USER":
            continue
        if c.delegate_acting_identity_id==identities[0].id:
            roots.add(pid)
        elif c.delegate_position_id in active and c.delegate_position_id!=pid and acyclic_root(c.delegate_position_id):
            delegated=assignments.get(c.delegate_position_id,[])
            if len(delegated)==1 and delegated[0].acting_identity_id==identities[0].id and c.delegate_position_id not in coverages:
                roots.add(pid)
    visited = set(roots)
    queue = [child for root in roots for child in children.get(root, [])]
    people = set()
    while queue:
        pid = queue.pop()
        if pid in visited:
            continue
        visited.add(pid)
        rows = assignments.get(pid, [])
        if len(rows) > 1:
            continue
        if rows:
            employee_id = actor_person(db, rows[0].acting_identity)
            if employee_id is not None and employee_id != manager_pid:
                people.add(employee_id)
        queue.extend(children.get(pid, []))
    return people.intersection(participants(db))


def team_overview(db, account):
    """Reporting hierarchy only; never a hard-coded staging roster."""
    return team_summary(db, employee_ids=reporting_team_person_ids(db, account))


def team_summary(db, *, employee_ids=None, registry_names=None):
    """None = authorized global Control view; an empty set = no people."""
    if employee_ids is not None:
        employee_ids = set(employee_ids)
        if not employee_ids:
            return []
    day = today()
    names = participants(db) if registry_names is None else registry_names
    if employee_ids is not None:
        names = {pid: name for pid,name in names.items() if pid in employee_ids}
    counts = {i: dict(name=name, open=0, late=0, blocked=0, projects=0, late_projects=0, followups=0) for i, name in names.items()}
    for row in activity_rows(db):
        pid = directory.resolve_employee_id(db, row.owner_employee_id)
        if employee_ids is not None and pid not in counts:
            continue
        item = counts.setdefault(pid, dict(name=person_name(db,pid), open=0, late=0, blocked=0, projects=0, late_projects=0, followups=0))
        item["open"] += 1
        item["late"] += int(row.due_date < day)
        item["followups"] += int(row.followup_date is not None and row.followup_date <= day and row.status in ("WAITING", "BLOCKED"))
        item["blocked"] += int(row.status == "BLOCKED")
    for task in db.scalars(select(m.ProjectTask).where(m.ProjectTask.percent_complete < 100)):
        try:
            pid = directory.context_person_id(db,"PROJECT_RESPONSIBLE",task.responsible_id)
        except ValueError:
            continue
        if pid in counts:
            counts[pid]["projects"] += 1
            counts[pid]["late_projects"] += int(projects.planned_end(task.planned_start_date, task.planned_duration_days) < day)
    if registry_names is not None:
        for pid, item in counts.items():
            item["registry_id"] = pid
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


def decision_actor(db, account):
    """Required confirmed identity; never invent a signature or new access."""
    pid = person_id(db, account)
    identities = own_identities(db, account)
    if pid is None or len(identities) != 1:
        raise ValueError("Decision records require one confirmed active Acting Identity. Ask your administrator.")
    return pid, identities[0]


def decision_rows(db, account, *, control=False):
    """A personal log or authorized control view; history remains read-only."""
    pid = person_id(db, account)
    if not control and pid is None:
        return []
    rows = [d for d in db.scalars(select(m.ManagementDecision).order_by(
        m.ManagementDecision.decision_date.desc(), m.ManagementDecision.id.desc()))
        if control or directory.resolve_employee_id(db, d.author_employee_id) == pid]
    if not rows:
        return []
    by_id = {d.id: [] for d in rows}
    for review in db.scalars(select(m.ManagementDecisionReview).where(
            m.ManagementDecisionReview.decision_id.in_(list(by_id))).order_by(m.ManagementDecisionReview.id)):
        by_id[review.decision_id].append(review)
    linked={d.id:[] for d in rows}
    allowed = None if control else set(manageable_people(db,account)) | {pid}
    for item in db.scalars(select(m.ManagementActivity).where(m.ManagementActivity.decision_id.in_(linked)).order_by(m.ManagementActivity.id)):
        if allowed is None or directory.resolve_employee_id(db,item.owner_employee_id) in allowed:
            linked[item.decision_id].append(item)
    result = []
    for row in rows:
        reviews = by_id[row.id]
        next_date = reviews[-1].next_review_date if reviews else row.review_date
        result.append(dict(decision=row, reviews=reviews, next_review=next_date,
                           author=person_name(db, row.author_employee_id), activities=linked[row.id]))
    return result


def record_decision(db, account, form):
    from . import operational_signature_service as signatures
    pid, identity = decision_actor(db, account)
    day = parse_date(form.get("decision_date"), "decision date")
    review = parse_date(form.get("review_date"), "review date")
    if day > today() or review < day:
        raise ValueError("Decision date must not be in the future; review cannot precede the decision.")
    row = m.ManagementDecision(author_employee_id=pid, author_account_id=account.id, author_identity_id=identity.id,
        title=required(form.get("title"), "Title", 200), rationale=required(form.get("rationale"), "Rationale"),
        expected_result=required(form.get("expected_result"), "Expected result"), reference=optional_reference(form),
        decision_date=day, review_date=review)
    db.add(row)
    db.flush()
    signatures.record_operational_signature(db, actor=identity, action="RECORD_DECISION",
        domain="MANAGEMENT", module="Decision Log", assurance_level=m.NORMAL_AUTHENTICATED_ACTION,
        scope_type="GLOBAL", scope_id=None, object_type="MANAGEMENT_DECISION", object_id=row.id,
        after_state=dict(title=row.title, expected_result=row.expected_result, decision_date=str(day), review_date=str(review), reference=row.reference),
        authority_used="Authenticated decision recording only; no external authorization", reason=row.rationale)
    return row


def record_decision_review(db, row, account, form, *, control=False):
    from . import operational_signature_service as signatures
    pid, identity = decision_actor(db, account)
    if not control and directory.resolve_employee_id(db, row.author_employee_id) != pid:
        raise PermissionError("Not your decision.")
    next_date = parse_date(form.get("next_review_date"), "next review date", optional=True)
    if next_date and next_date <= today():
        raise ValueError("Next review date must follow today.")
    review = m.ManagementDecisionReview(decision_id=row.id, reviewer_account_id=account.id,
        reviewer_identity_id=identity.id, actual_result=required(form.get("actual_result"), "Actual result"),
        assessment=required(form.get("assessment"), "Assessment / lesson"), next_review_date=next_date)
    db.add(review)
    db.flush()
    signatures.record_operational_signature(db, actor=identity, action="REVIEW_DECISION",
        domain="MANAGEMENT", module="Decision Log", assurance_level=m.NORMAL_AUTHENTICATED_ACTION,
        scope_type="GLOBAL", scope_id=None, object_type="MANAGEMENT_DECISION_REVIEW", object_id=review.id,
        after_state=dict(decision_id=row.id, actual_result=review.actual_result,
                         next_review_date=str(next_date) if next_date else None),
        authority_used="Management Control review" if control else "Author's own review",
        reason=review.assessment)
    return review


def daily_brief(db, account, *, control=False, day=None):
    """Current-day, read-only projection. No external delivery or automatic decisions."""
    day = day or today()
    rows = activity_rows(db, None if control else account, closed=True)
    open_rows = [row for row in rows if row.status in OPEN]
    focus = [(row, activity_flags(row, day)) for row in open_rows]
    focus = [(row, flags) for row, flags in focus if flags]
    focus.sort(key=lambda pair: (pair[0].status != "BLOCKED", pair[0].due_date, pair[0].id))
    projects_rows = control_projects(db) if control else [
        (task, project, "", due) for task, project, due in personal_projects(db, account)]
    due_tasks = [r for r in projects_rows if r[0].percent_complete < 100 and r[-1] <= day]
    due_tasks.sort(key=lambda r: (r[-1], r[0].id))
    due_decisions = [r for r in decision_rows(db, account, control=control)
                     if r["next_review"] is not None and r["next_review"] <= day]
    due_decisions.sort(key=lambda r: (r["next_review"], r["decision"].id))
    def local_date(dt):
        return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(ZONE).date() if dt else None
    return dict(day=day, focus=focus, projects=due_tasks, decisions=due_decisions,
                attention=personal_attention(db, account), open_count=len(open_rows),
                completed=[r for r in rows if r.status == "DONE" and local_date(r.completed_at) == day],
                reviews=[r for r in rows if r.status == "DONE" and r.verification_required and r.verified_at is None] if control else [],
                owner_names={r.owner_employee_id: person_name(db, r.owner_employee_id) for r in rows} if control else {})


def global_control(db, account):
    return (access.account_may_use_domain_item(db, account, "MANAGEMENT", "control")
            and access.account_is_domain_admin(db, account, "MANAGEMENT"))


def manageable_people(db, account):
    if global_control(db, account):
        return participants(db)
    ids = reporting_team_person_ids(db, account)
    return {pid: name for pid, name in participants(db).items() if pid in ids}


def assert_manageable(db, actor, activity):
    if global_control(db, actor):
        return
    if directory.resolve_employee_id(db, activity.owner_employee_id) not in reporting_team_person_ids(db, actor):
        raise PermissionError("This activity is outside your team.")


def block_items(db, activity):
    return list(db.scalars(select(m.AttentionItem).where(
        m.AttentionItem.source_domain == "MANAGEMENT",
        m.AttentionItem.source_reference == f"management-activity:{activity.id}",
        m.AttentionItem.status.in_(("OPEN", "ACKNOWLEDGED")))))


def close_block(db, activity, actor):
    identities = own_identities(db, actor)
    if len(identities) != 1 and block_items(db, activity):
        raise ValueError("A confirmed identity is required to clear the block.")
    for item in block_items(db, activity):
        attention_service.cancel_attention(db, item=item, by=identities[0])


def route_block(db, activity):
    items = block_items(db, activity)
    item = items[0] if items else attention_service.create_attention(
        db, source_domain="MANAGEMENT", source_process_name="Management Control",
        source_reference=f"management-activity:{activity.id}", reason=f"Blocked activity: {activity.title}",
        priority="HIGH", proposed_action="Review blocked commitment in Team Control.")
    recipient = None
    owner_pid = directory.resolve_employee_id(db, activity.owner_employee_id)
    accounts = list(db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.status == "ACTIVE").order_by(m.RFOneAccount.id)))
    for account in sorted(accounts, key=lambda a: (a.id != activity.created_by_account_id, global_control(db, a), a.id)):
        pid = person_id(db, account)
        if pid is None or pid == owner_pid:
            continue
        if not global_control(db, account) and owner_pid not in reporting_team_person_ids(db, account):
            continue
        identities = own_identities(db, account)
        if len(identities) == 1:
            recipient = identities[0]
            break
    if recipient:
        item.resolved_recipient_acting_identity_id = recipient.id
        item.resolved_process_owner_position_id = None
        item.resolution_path = "MGMT_ASSIGNER_OR_TEAM"
        item.routing_unresolved_reason = None
        attention_service._append_routing_history(db, item=item, owner_position_id=None,
            resolved_recipient_acting_identity_id=recipient.id, resolution_path=item.resolution_path, unresolved_reason=None)
    else:
        item.resolved_recipient_acting_identity_id = None
        item.resolution_path = None
        item.resolved_process_owner_position_id = None
        item.routing_unresolved_reason = "No authorized assigner, manager or Owner with confirmed identity"
        attention_service._append_routing_history(db, item=item, owner_position_id=None,
            resolved_recipient_acting_identity_id=None, resolution_path=None, unresolved_reason=item.routing_unresolved_reason)
    return bool(recipient)


def manage_activity(db, activity, actor, form):
    assert_manageable(db, actor, activity)
    reason = required(form.get("reason"), "Reason")
    action = form.get("action")
    before = dict(status=activity.status, owner=activity.owner_employee_id,
                  evidence=activity.evidence, completed_at=str(activity.completed_at), verified_at=str(activity.verified_at))
    if action == "cancel":
        if activity.status not in OPEN:
            raise ValueError("Only open work can be cancelled.")
        close_block(db, activity, actor)
        activity.status = "CANCELLED"
        activity.followup_date = None
    elif action == "reassign":
        if activity.status not in OPEN:
            raise ValueError("Only open work can be reassigned.")
        try:
            pid = int(form.get("owner_employee_id", ""))
        except ValueError:
            raise ValueError("Choose a new owner.") from None
        if pid not in manageable_people(db, actor) or pid == activity.owner_employee_id:
            raise ValueError("Choose a different authorized team member.")
        close_block(db, activity, actor)
        activity.owner_employee_id = pid
        activity.status = "ASSIGNED"
        activity.accepted_at = activity.blocked_at = activity.followup_date = activity.scheduled_date = None
        activity.evidence = None
    elif action == "reject":
        if activity.status != "DONE" or not activity.verification_required or activity.verified_at:
            raise ValueError("Only results awaiting verification can be returned.")
        if person_id(db, actor) in (None, directory.resolve_employee_id(db, activity.owner_employee_id)):
            raise ValueError("Independent reviewer required.")
        activity.status = "IN_PROGRESS"
        activity.completed_at = activity.verified_at = activity.verified_by_account_id = None
        activity.next_action = reason
        activity.evidence = None
    else:
        raise ValueError("Invalid action.")
    _event(db, activity, actor.id, action.upper(), before=before, reason=reason,
           owner=activity.owner_employee_id, status=activity.status)


def resolve_routine_gap(db, actor, gap, form):
    if not global_control(db, actor):
        raise PermissionError("Global routine control required.")
    if gap.resolved_at:
        raise ValueError("Occurrence already resolved.")
    rule = db.get(m.ManagementRoutine, gap.routine_id)
    reason = required(form.get("reason"), "Reason")
    pid = int(form.get("owner_employee_id", ""))
    if pid not in manageable_people(db, actor):
        raise ValueError("Select an authorized recipient.")
    if db.scalar(select(m.ManagementActivity.id).where(m.ManagementActivity.routine_id == rule.id,
            m.ManagementActivity.due_date == gap.due_date)):
        raise ValueError("Occurrence already exists.")
    row = m.ManagementActivity(owner_employee_id=pid, routine_id=rule.id, title=rule.title,
        expected_result=rule.expected_result, verification=rule.verification,
        verification_required=rule.verification_required, reference=rule.reference, priority="NORMAL",
        due_date=gap.due_date, next_action=rule.expected_result, status="ASSIGNED",
        created_by_account_id=actor.id)
    db.add(row); db.flush()
    _event(db, row, actor.id, "GAP_ASSIGNED", reason=reason, owner=pid, due=str(gap.due_date))
    gap.resolved_at = datetime.now(UTC)
    gap.resolved_by_account_id = actor.id

def verification_choice(form):
    value = form.get("verification_required", "1")
    if value not in ("0","1"):
        raise ValueError("Invalid verification option.")
    return value == "1"
