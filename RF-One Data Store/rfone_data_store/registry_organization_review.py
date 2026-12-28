"""Review Registry role changes against Organization; Registry history is the source."""
from collections import defaultdict
from datetime import datetime, UTC
from sqlalchemy import select
from . import access_profiles as p, models as m, employee_directory as directory
from . import management_service as mg, organizational_responsibility_service as org

def proposals(db):
    members={x.id:x for x in db.scalars(select(p.CompanyMembership))}
    assignments={x.id:x for x in db.scalars(select(p.RoleProfileAssignment))}
    people=mg.identity_people(db)
    latest={}; reviewed={}
    actions=("ROLE_ASSIGN","ROLE_EFFECTIVE_CHANGE","PROFILE_WITHDRAW","ORGANIZATION_ROLE_REVIEW")
    def person(member):
        if member is None: return None
        return directory.resolve_employee_id(db,member.employee_id) if member.employee_id is not None else people.get(("RFONE_ACCOUNT",member.account_id))
    for e in db.scalars(select(p.ProfileEvent).where(p.ProfileEvent.action.in_(actions)).order_by(p.ProfileEvent.id)):
        d=e.details or {}
        if e.action=="ORGANIZATION_ROLE_REVIEW":
            reviewed[d.get("employee_id")]=max(reviewed.get(d.get("employee_id"),0),d.get("source_event_id",0)); continue
        mid=d.get("membership_id")
        if e.action=="PROFILE_WITHDRAW":
            if d.get("kind")=="membership": mid=d.get("id")
            elif d.get("kind")=="assignment":
                a=assignments.get(d.get("id")); mid=a.membership_id if a else None
        pid=person(members.get(mid))
        if pid is not None: latest[pid]=e.id
    result=[]
    now=datetime.now(UTC)
    actors={a.id:a for a in db.scalars(select(m.ActingIdentity).where(m.ActingIdentity.is_active,m.ActingIdentity.kind=="HUMAN_USER"))}
    positions={a.id:a for a in db.scalars(select(m.Position).where(m.Position.is_active))}
    occupied=defaultdict(list)
    for row in db.scalars(select(m.PositionAssignment).where(m.PositionAssignment.valid_from<=now,
        (m.PositionAssignment.valid_to.is_(None)) | (m.PositionAssignment.valid_to>now))):
        pid=people.get(("ACTING_IDENTITY",row.acting_identity_id))
        if pid and row.position_id in positions:occupied[pid].append(positions[row.position_id].name)
    roles=defaultdict(list)
    for a,member,role,company in db.execute(select(p.RoleProfileAssignment,p.CompanyMembership,m.RestaurantRole,p.CompanyContext)
        .join(p.CompanyMembership,p.RoleProfileAssignment.membership_id==p.CompanyMembership.id)
        .join(m.RestaurantRole,m.RestaurantRole.id==p.RoleProfileAssignment.role_id)
        .join(p.CompanyContext,p.CompanyContext.id==p.CompanyMembership.company_id)
        .where(p.RoleProfileAssignment.valid_from<=now,p.CompanyMembership.valid_from<=now,
               (p.RoleProfileAssignment.valid_to.is_(None)) | (p.RoleProfileAssignment.valid_to>now),
               (p.CompanyMembership.valid_to.is_(None)) | (p.CompanyMembership.valid_to>now),
               p.CompanyContext.active,m.RestaurantRole.active.is_not(False))):
        pid=person(member)
        if pid:roles[pid].append(f"{role.name} · {company.name}")
    for pid,event_id in latest.items():
        if event_id<=reviewed.get(pid,0): continue
        employee=db.get(m.Employee,pid)
        if employee:
            result.append(dict(employee_id=pid,name=employee.display_name,source_event_id=event_id,
                 roles=sorted(set(roles[pid])),positions=sorted(set(occupied[pid])),
                 identities=[a.id for a in actors.values() if people.get(("ACTING_IDENTITY",a.id))==pid]))
    return sorted(result,key=lambda r:(r["name"] or "",r["employee_id"]))

def confirm(db, account, employee_id, source_event_id, reason, position_id=None):
    # Serialize reviews for this person; reject stale proposals instead of confirming a new change.
    if not db.scalar(select(m.Employee.id).where(m.Employee.id==employee_id).with_for_update()):
        raise ValueError("Person not found.")
    proposal=next((r for r in proposals(db) if r["employee_id"]==employee_id),None)
    if not proposal or proposal["source_event_id"]!=source_event_id:
        raise ValueError("Registry changed or this proposal was already reviewed. Refresh first.")
    reason=(reason or "").strip()
    if not reason:raise ValueError("Record the reason for your review.")
    if position_id:
        if len(proposal["identities"])!=1 or not proposal["roles"]:
            raise ValueError("A current role and one confirmed Acting Identity are required.")
        employee=db.get(m.Employee,employee_id)
        if not directory.employee_is_active(employee,[]):raise ValueError("Person is not active.")
        pos=db.scalar(select(m.Position).where(m.Position.id==position_id,m.Position.is_active).with_for_update())
        if pos is None:raise ValueError("Choose an active position.")
        now=datetime.now(UTC)
        if db.scalar(select(m.PositionAssignment.id).where(m.PositionAssignment.position_id==pos.id,
            (m.PositionAssignment.valid_to.is_(None)) | (m.PositionAssignment.valid_to>now))):
            raise ValueError("Choose a vacant position with no future assignment. Existing responsibilities must be changed explicitly.")
        org.assign_occupant(db,position=pos,occupant=db.get(m.ActingIdentity,proposal["identities"][0]),valid_from=now)
    p.event(db,"ORGANIZATION_ROLE_REVIEW",account.id,employee_id=employee_id,source_event_id=source_event_id,
        reason=reason,position_id=position_id)
    db.flush()
