"""Shared role profiles, company memberships and additive effective permissions.

No network, commits or employment/payroll changes. Caller owns transactions.
"""
from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime, timezone
from types import SimpleNamespace
from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, JSON, String, UniqueConstraint, select, func, text
from . import models as m
from . import employee_directory as directory

company_context = ContextVar('rfone_access_company', default=None)
Index('uq_shared_profile_role_name',func.lower(m.RestaurantRole.name),unique=True,
      postgresql_where=text('restaurant_id IS NULL'),sqlite_where=text('restaurant_id IS NULL'))
Index('uq_shared_profile_area_name',func.lower(m.OperationalArea.name),unique=True,
      postgresql_where=text('restaurant_id IS NULL'),sqlite_where=text('restaurant_id IS NULL'))


class CompanyContext(m.Base):
    __tablename__='rfone_company_contexts'
    __table_args__=(CheckConstraint("kind IN ('COMPANY','GROUP')",name='ck_rfone_company_kind'),)
    id=Column(Integer,primary_key=True)
    name=Column(String(255),nullable=False,unique=True)
    kind=Column(String(16),nullable=False,default='COMPANY')
    legal_entity_id=Column(ForeignKey('legal_entities.id'),unique=True)
    active=Column(Boolean,nullable=False,default=True,server_default=text('true'))


class CompanyMembership(m.Base):
    __tablename__='rfone_person_company_memberships'
    __table_args__=(
        CheckConstraint('(employee_id IS NOT NULL AND account_id IS NULL) OR (employee_id IS NULL AND account_id IS NOT NULL)',name='ck_company_membership_target'),
        Index('uq_company_employee_open','employee_id','company_id',unique=True,postgresql_where=text('valid_to IS NULL AND employee_id IS NOT NULL'),sqlite_where=text('valid_to IS NULL AND employee_id IS NOT NULL')),
        Index('uq_company_account_open','account_id','company_id',unique=True,postgresql_where=text('valid_to IS NULL AND account_id IS NOT NULL'),sqlite_where=text('valid_to IS NULL AND account_id IS NOT NULL')),
    )
    id=Column(Integer,primary_key=True)
    employee_id=Column(ForeignKey('employees.id'),index=True)
    account_id=Column(ForeignKey('rfone_accounts.id'),index=True)
    company_id=Column(ForeignKey('rfone_company_contexts.id'),nullable=False,index=True)
    # REGISTRY_EFFECTIVE_DATE_001: valid_from is the EFFECTIVE start (can be set in
    # the past and corrected); recorded_at is when it was entered, never changed.
    valid_from=Column(DateTime(timezone=True),nullable=False,default=lambda:datetime.now(timezone.utc))
    valid_to=Column(DateTime(timezone=True))
    recorded_at=Column(DateTime(timezone=True),nullable=False,default=lambda:datetime.now(timezone.utc),server_default=func.now())
    # PR #50 (Product Owner, 2026-12-17): Clover keeps one role per employee per merchant. With more than one
    # role at this company, the manager chooses the one synchronized to Clover; NULL = no choice made.
    clover_role_id=Column(ForeignKey('restaurant_roles.id', name='fk_company_membership_clover_role'))


class RoleProfileAssignment(m.Base):
    __tablename__='rfone_role_profile_assignments'
    __table_args__=(Index('uq_profile_assignment_open','membership_id','role_id','area_id',unique=True,postgresql_where=text('valid_to IS NULL'),sqlite_where=text('valid_to IS NULL')),)
    id=Column(Integer,primary_key=True)
    membership_id=Column(ForeignKey('rfone_person_company_memberships.id'),nullable=False,index=True)
    role_id=Column(ForeignKey('restaurant_roles.id'),nullable=False,index=True)
    area_id=Column(ForeignKey('operational_areas.id'),nullable=False)
    # REGISTRY_EFFECTIVE_DATE_001: effective start vs entered on (see CompanyMembership).
    valid_from=Column(DateTime(timezone=True),nullable=False,default=lambda:datetime.now(timezone.utc))
    valid_to=Column(DateTime(timezone=True))
    recorded_at=Column(DateTime(timezone=True),nullable=False,default=lambda:datetime.now(timezone.utc),server_default=func.now())


class RolePermission(m.Base):
    __tablename__='rfone_role_permissions'
    __table_args__=(UniqueConstraint('role_id','domain_code',name='uq_profile_role_domain'),CheckConstraint("scope IN ('ALL','SELECTED')",name='ck_profile_permission_scope'))
    id=Column(Integer,primary_key=True)
    role_id=Column(ForeignKey('restaurant_roles.id'),nullable=False,index=True)
    domain_code=Column(String(64),nullable=False)
    scope=Column(String(16),nullable=False,default='ALL')
    role_code=Column(String(64))
    items=Column(JSON,nullable=False,default=list)


class CompanyRoleArea(m.Base):
    """The area of a role in one company (REGISTRY_ROLE_AREA_001, migration
    r5a120261129). One row per (company, role); set only from Roles & Areas."""
    __tablename__='registry_company_role_areas'
    __table_args__=(UniqueConstraint('company_id','restaurant_role_id',name='uq_registry_company_role_area'),)
    id=Column(Integer,primary_key=True)
    company_id=Column(ForeignKey('rfone_company_contexts.id'),nullable=False,index=True)
    restaurant_role_id=Column(ForeignKey('restaurant_roles.id'),nullable=False)
    operational_area_id=Column(ForeignKey('operational_areas.id'),nullable=False)
    updated_at=Column(DateTime(timezone=True),nullable=False,server_default=func.now())
    updated_by_account_id=Column(ForeignKey('rfone_accounts.id'))


class ProfileEvent(m.Base):
    __tablename__='rfone_access_profile_events'
    id=Column(Integer,primary_key=True)
    account_id=Column(ForeignKey('rfone_accounts.id'))
    action=Column(String(64),nullable=False)
    details=Column(JSON,nullable=False,default=dict)
    created_at=Column(DateTime(timezone=True),nullable=False,server_default=func.now())


class RegistryCreateRequest(m.Base):
    """REGISTRY_ADD_PERSON_001 (Product Owner, 2026-12-18): one Add person submission creates one card.
    The modal sends a token generated when it opens; the primary key makes a repeated or simultaneous
    submission of the same token wait for the first one and then find its card instead of creating another
    (migration r1a120261218)."""
    __tablename__='registry_person_create_requests'
    token=Column(String(64),primary_key=True)
    employee_id=Column(ForeignKey('employees.id'),index=True)
    account_id=Column(ForeignKey('rfone_accounts.id'))
    created_at=Column(DateTime(timezone=True),nullable=False,default=lambda:datetime.now(timezone.utc),server_default=func.now())


def event(db,action,actor=None,**details):
    db.add(ProfileEvent(account_id=actor,action=action,details=details))


def active(value):
    return value is not None and value.active is not False


def _name(value):
    value=' '.join((value or '').split())
    if not value or len(value)>255:raise ValueError('Enter a name of 1–255 characters.')
    return value


# ---------------------------------------------------------------------------
# Roles & Areas (REGISTRY_ROLE_AREA_001, Product Owner 2026-11-29). In each
# company every role belongs to ONE area, chosen in the Roles & Areas table
# (`set_company_role_areas`) and nowhere else; several roles may share an area.
# A person's assignment takes the area of its role in that company.
#   * A company row (`CompanyRoleArea`) wins.
#   * While NO company has chosen for the role, the existing catalog link
#     (`operational_area_roles`) is used when it names exactly one active area,
#     so current values are preserved. The first choice records that value for
#     the other companies, so a choice in one company never changes another.
#   * Otherwise the role has no area there: it is reported, never guessed.
# `operational_area_roles` stays the list of allowed (area, role) pairs that the
# permission rules join on; a pair is added when a company chooses it and is
# never removed here.
# ---------------------------------------------------------------------------

def role_area_ids(db,role_id):
    """All catalog areas linked to the role, active or archived, sorted."""
    return sorted(db.scalars(select(m.OperationalAreaRole.operational_area_id).where(
        m.OperationalAreaRole.restaurant_role_id==role_id)))


def _catalog_area(db,role_id):
    ids=[i for i in role_area_ids(db,role_id) if active(db.get(m.OperationalArea,i))]
    return ids[0] if len(ids)==1 else None


def company_role_area(db,company_id,role_id):
    """The area of the role in the company, or None when it is not decided."""
    row=db.scalar(select(CompanyRoleArea).where(CompanyRoleArea.company_id==company_id,
        CompanyRoleArea.restaurant_role_id==role_id))
    if row is not None:return row.operational_area_id
    if db.scalar(select(CompanyRoleArea.id).where(CompanyRoleArea.restaurant_role_id==role_id).limit(1)) is not None:return None
    return _catalog_area(db,role_id)


def company_role_areas(db,company_id):
    """For every active role: its area in the company and why ('COMPANY', 'CATALOG'),
    or the reason it has none ('NO_AREA', 'SEVERAL_AREAS'). An area that is archived
    is still returned (flag `archived`) so the table shows the real current value."""
    rows={r.restaurant_role_id:r.operational_area_id for r in db.scalars(select(CompanyRoleArea).where(CompanyRoleArea.company_id==company_id))}
    chosen_somewhere=set(db.scalars(select(CompanyRoleArea.restaurant_role_id)))
    out={}
    for role in db.scalars(select(m.RestaurantRole).order_by(m.RestaurantRole.name,m.RestaurantRole.id)):
        if not active(role):continue
        if role.id in rows:
            area_id,source,candidates=rows[role.id],'COMPANY',[rows[role.id]]
        else:
            candidates=[] if role.id in chosen_somewhere else [i for i in role_area_ids(db,role.id) if active(db.get(m.OperationalArea,i))]
            area_id=candidates[0] if len(candidates)==1 else None
            source='CATALOG' if area_id else ('SEVERAL_AREAS' if candidates else 'NO_AREA')
        out[role.id]={'area_id':area_id,'source':source,'candidates':candidates,
                      'archived':area_id is not None and not active(db.get(m.OperationalArea,area_id))}
    return out


def role_area_conflicts(db,company_id):
    """Roles of the company to be decided by the Product Owner: no area, several
    catalog areas, an archived area, or current assignments recorded in an area
    different from the role's area."""
    out=[]
    view=company_role_areas(db,company_id)
    names={r.id:r.name for r in db.scalars(select(m.RestaurantRole))}
    other=defaultdict(int)
    for role_id,area_id in db.execute(select(RoleProfileAssignment.role_id,RoleProfileAssignment.area_id).join(CompanyMembership,
            CompanyMembership.id==RoleProfileAssignment.membership_id).where(CompanyMembership.company_id==company_id,
            CompanyMembership.valid_to.is_(None),RoleProfileAssignment.valid_to.is_(None))):
        if role_id in view and view[role_id]['area_id'] is not None and area_id!=view[role_id]['area_id']:other[role_id]+=1
    for role_id,item in view.items():
        reason=None
        if item['source']=='NO_AREA':reason='NO_AREA'
        elif item['source']=='SEVERAL_AREAS':reason='SEVERAL_AREAS'
        elif item['archived']:reason='ARCHIVED_AREA'
        elif other.get(role_id):reason='ASSIGNMENTS_IN_OTHER_AREA'
        if reason:out.append({'role_id':role_id,'role':names[role_id],'reason':reason,'area_ids':item['candidates'],'assignments':other.get(role_id,0)})
    return out


def _follow_company_role_area(db,company_id,role_id,area_id,actor=None):
    """Move the CURRENT assignments of the role in the company to `area_id`: the old
    row is closed and a new one opened (history kept). Other companies untouched."""
    now=datetime.now(timezone.utc);moved=[]
    rows=list(db.scalars(select(RoleProfileAssignment).join(CompanyMembership,CompanyMembership.id==RoleProfileAssignment.membership_id).where(
        CompanyMembership.company_id==company_id,CompanyMembership.valid_to.is_(None),RoleProfileAssignment.role_id==role_id,
        RoleProfileAssignment.valid_to.is_(None),RoleProfileAssignment.area_id!=area_id).with_for_update(of=RoleProfileAssignment)))
    for row in rows:
        row.valid_to=now;db.flush()
        twin=db.scalar(select(RoleProfileAssignment).where(RoleProfileAssignment.membership_id==row.membership_id,
            RoleProfileAssignment.role_id==role_id,RoleProfileAssignment.area_id==area_id,RoleProfileAssignment.valid_to.is_(None)))
        if twin is None:
            twin=RoleProfileAssignment(membership_id=row.membership_id,role_id=role_id,area_id=area_id,valid_from=now)
            db.add(twin);db.flush()
        moved.append({'closed':row.id,'open':twin.id,'from_area':row.area_id})
    return moved


def _lock_roles(db, role_ids):
    # Lock roles before membership rows so a person save and an area change
    # agree on the current area, including the first choice in any company.
    return {role.id: role for role in db.scalars(
        select(m.RestaurantRole).where(m.RestaurantRole.id.in_(role_ids))
        .order_by(m.RestaurantRole.id).with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )}


def set_company_role_areas(db, *, company_id, areas, expected_areas, actor=None):
    """Apply only changes made in this form, if the displayed area is still current."""
    company = db.get(CompanyContext, company_id)
    if not active(company):
        raise ValueError('Choose an active company.')
    requested = {}
    for role_id, value in areas.items():
        if not str(value or '').strip():
            continue
        if role_id not in expected_areas:
            raise ValueError('Reload Roles & Areas before saving.')
        area_id = int(value)
        expected = int(expected_areas[role_id]) if expected_areas[role_id] else None
        if area_id != expected:
            requested[int(role_id)] = (area_id, expected)
    if not requested:
        return []

    roles = _lock_roles(db, requested)
    pending = []
    for role_id, (area_id, expected) in sorted(requested.items()):
        role = roles.get(role_id)
        if not active(role):
            raise ValueError('Choose active roles only.')
        before = company_role_area(db, company.id, role_id)
        if before == area_id:
            continue
        if before != expected:
            raise ValueError(f'{role.name}: the area changed while the page was open. Review the current area and try again.')
        if not active(db.get(m.OperationalArea, area_id)):
            raise ValueError(f'{role.name}: choose an active area.')
        pending.append((role_id, before, area_id))
    if not pending:
        return []

    # Lock every affected membership, in the same order as Edit person,
    # before closing or opening any assignment.
    db.scalars(select(CompanyMembership.id).where(
        CompanyMembership.company_id == company.id, CompanyMembership.valid_to.is_(None),
        select(RoleProfileAssignment.id).where(
            RoleProfileAssignment.membership_id == CompanyMembership.id,
            RoleProfileAssignment.valid_to.is_(None),
            RoleProfileAssignment.role_id.in_([role_id for role_id, _, _ in pending]),
        ).exists(),
    ).order_by(CompanyMembership.id).with_for_update()).all()

    changes = []
    for role_id, before, area_id in pending:
        first_choice = db.scalar(select(CompanyRoleArea.id).where(
            CompanyRoleArea.restaurant_role_id == role_id).limit(1)) is None
        catalog = _catalog_area(db, role_id) if first_choice else None
        if catalog is not None:
            for other in db.scalars(select(CompanyContext.id).where(CompanyContext.id != company.id)):
                db.add(CompanyRoleArea(company_id=other, restaurant_role_id=role_id,
                                       operational_area_id=catalog, updated_by_account_id=actor))
        if db.get(m.OperationalAreaRole, (area_id, role_id)) is None:
            db.add(m.OperationalAreaRole(operational_area_id=area_id, restaurant_role_id=role_id))
        db.flush()
        row = db.scalar(select(CompanyRoleArea).where(
            CompanyRoleArea.company_id == company.id, CompanyRoleArea.restaurant_role_id == role_id))
        if row is None:
            db.add(CompanyRoleArea(company_id=company.id, restaurant_role_id=role_id,
                                   operational_area_id=area_id, updated_by_account_id=actor))
        else:
            row.operational_area_id = area_id
            row.updated_by_account_id = actor
            row.updated_at = datetime.now(timezone.utc)
        db.flush()
        moved = _follow_company_role_area(db, company.id, role_id, area_id, actor)
        changes.append({'role_id': role_id, 'before': before, 'after': area_id, 'assignments': moved})
    event(db, 'COMPANY_ROLE_AREAS', actor, company_id=company.id, changes=changes)
    db.flush()
    return changes


def save_area(db,*,name,area_id=None,actor=None):
    name=_name(name)
    area=db.get(m.OperationalArea,area_id) if area_id else m.OperationalArea(restaurant_id=None,active=True)
    if area is None:raise ValueError('Area not found.')
    duplicate=db.scalar(select(m.OperationalArea.id).where(func.lower(m.OperationalArea.name)==name.lower(),
        m.OperationalArea.id!=(area.id or -1)))
    if duplicate:raise ValueError('This area already exists in the same catalog.')
    before=area.name;area.name=name;db.add(area);db.flush()
    event(db,'AREA_SAVE',actor,id=area.id,before=before,name=name)
    return area


def save_role(db,*,name,area_ids=None,role_id=None,actor=None):
    """Create or rename a role. `area_ids=None` (Manage roles) leaves the catalog
    areas as they are; a new role then has no area until one is chosen in the
    Roles & Areas table. A list (Reparti e ruoli) sets the catalog areas."""
    name=_name(name)
    if area_ids is not None:
        area_ids=set(int(i) for i in area_ids)
        if not area_ids:raise ValueError('Choose at least one area.')
        areas=list(db.scalars(select(m.OperationalArea).where(m.OperationalArea.id.in_(area_ids))))
        if len(areas)!=len(area_ids) or not all(active(a) for a in areas):raise ValueError('Choose active areas only.')
    role=db.get(m.RestaurantRole,role_id) if role_id else m.RestaurantRole(restaurant_id=None,active=True)
    if role is None:raise ValueError('Role not found.')
    duplicate=db.scalar(select(m.RestaurantRole.id).where(func.lower(m.RestaurantRole.name)==name.lower(),
        m.RestaurantRole.id!=(role.id or -1)))
    if duplicate:raise ValueError('This role already exists in the same catalog.')
    before=role.name;role.name=name;db.add(role);db.flush()
    if area_ids is not None:
        previous=list(db.scalars(select(m.OperationalAreaRole).where(m.OperationalAreaRole.restaurant_role_id==role.id)))
        for pair in previous:
            if pair.operational_area_id not in area_ids:db.delete(pair)
        old={p.operational_area_id for p in previous}
        for identity in area_ids-old:db.add(m.OperationalAreaRole(restaurant_role_id=role.id,operational_area_id=identity))
    event(db,'ROLE_SAVE',actor,id=role.id,before=before,name=name,area_ids=sorted(area_ids) if area_ids is not None else None)
    db.flush();return role


def set_archived(db,kind,identity,archived,actor=None):
    model={'role':m.RestaurantRole,'area':m.OperationalArea,'company':CompanyContext}.get(kind)
    value=db.get(model,identity) if model else None
    if value is None:raise ValueError('Record not found.')
    value.active=not archived;event(db,'CATALOG_ARCHIVE' if archived else 'CATALOG_RESTORE',actor,kind=kind,id=identity)
    db.flush()


def save_permissions(db,role_id,values,domains,actor=None):
    role=db.get(m.RestaurantRole,role_id)
    if not active(role):raise ValueError('An active role is required.')
    registry={d.code:d for d in domains}
    if set(values)-set(registry):raise ValueError('Unknown domain.')
    normalized={}
    for code,entry in values.items():
        mode=entry.get('mode','none');level=(entry.get('role') or '').strip().lower()
        if mode not in ('none','all','selected'):raise ValueError('Invalid permission scope.')
        permitted={'','admin','trainer','student'} if code=='TRAINING' else {'','admin'}
        if level not in permitted:raise ValueError('Invalid domain role.')
        items=sorted(set(entry.get('items',[])))
        allowed={i.code for i in registry[code].items}
        if set(items)-allowed:raise ValueError('Unknown domain function.')
        if mode=='selected' and (not items or not allowed):raise ValueError('Choose at least one function or the whole domain.')
        if mode!='none':normalized[code]={'scope':'ALL' if mode=='all' else 'SELECTED','role_code':level or None,'items':items if mode=='selected' else []}
    previous=list(db.scalars(select(RolePermission).where(RolePermission.role_id==role_id)))
    before={p.domain_code:{'scope':p.scope,'role_code':p.role_code,'items':p.items} for p in previous}
    by_code={p.domain_code:p for p in previous}
    for code,p in by_code.items():
        if code not in normalized:db.delete(p)
    for code,entry in normalized.items():
        p=by_code.get(code) or RolePermission(role_id=role_id,domain_code=code)
        p.scope,p.role_code,p.items=entry['scope'],entry['role_code'],entry['items'];db.add(p)
    event(db,'ROLE_PERMISSIONS',actor,role_id=role_id,before=before,after=normalized)
    db.flush()


def person_target(db,target):
    try:kind,identity=target.split(':');identity=int(identity)
    except (ValueError,AttributeError):raise ValueError('Choose a person or external account.')
    if kind=='account':
        account=db.get(m.RFOneAccount,identity)
        if account is None or account.status!='ACTIVE':raise ValueError('Choose an active account.')
        person_id=directory.context_person_id(db,'RFONE_ACCOUNT',identity)
        if person_id is None:return None,identity
        identity=person_id
    elif kind!='employee':raise ValueError('Invalid person reference.')
    identity=directory.resolve_employee_id(db,identity)
    person=db.get(m.Employee,identity)
    if person is None or not directory.employee_is_active(person,[]):raise ValueError('Dismissed people cannot receive new assignments.')
    return identity,None


def normalize_linked_memberships(db, employee_id, actor=None):
    """One current Registry membership per person/company; the login is only a bridge.

    Retire redundant account memberships without deleting their history. A lone
    account membership can be transferred intact. Conflicting assignments are
    not silently discarded or granted: they require an explicit reconciliation.
    """
    condition=membership_target_condition(db,employee_id,None)
    rows=list(db.scalars(select(CompanyMembership).where(condition,CompanyMembership.valid_to.is_(None))
                         .order_by(CompanyMembership.company_id,CompanyMembership.id).with_for_update()))
    by_company={}
    for row in rows:
        by_company.setdefault(row.company_id,[]).append(row)
    for company_id,group in by_company.items():
        primary=next((v for v in group if v.employee_id==employee_id),group[0])
        if primary.employee_id is None:
            previous_account=primary.account_id
            primary.account_id=None
            primary.employee_id=employee_id
            event(db,'MEMBERSHIP_IDENTITY_LINKED',actor,membership_id=primary.id,
                  employee_id=employee_id,previous_account_id=previous_account)
            db.flush()
        current_roles={(a.role_id,a.area_id) for a in db.scalars(select(RoleProfileAssignment).where(
            RoleProfileAssignment.membership_id==primary.id,RoleProfileAssignment.valid_to.is_(None)))}
        for other in group:
            if other.id==primary.id:
                continue
            other_roles={(a.role_id,a.area_id) for a in db.scalars(select(RoleProfileAssignment).where(
                RoleProfileAssignment.membership_id==other.id,RoleProfileAssignment.valid_to.is_(None)))}
            if not other_roles.issubset(current_roles) or (other.clover_role_id and
                    primary.clover_role_id and other.clover_role_id!=primary.clover_role_id):
                raise ValueError('Conflicting account and Registry assignments: reconcile this company in Registry before saving.')
            if primary.clover_role_id is None:
                primary.clover_role_id=other.clover_role_id
            withdraw(db,'membership',other.id,actor)
            event(db,'REGISTRY_MEMBERSHIP_CANONICALIZED',actor,employee_id=employee_id,
                  company_id=company_id,membership_id=primary.id,retired_membership_id=other.id)
    db.flush()


def membership(db,target,company_id,actor=None):
    employee,account=person_target(db,target)
    company=db.get(CompanyContext,company_id)
    if not active(company):raise ValueError('Choose an active company.')
    if employee is not None:
        normalize_linked_memberships(db,employee,actor)
    condition=membership_target_condition(db,employee,account)
    row=db.scalar(select(CompanyMembership).where(condition,CompanyMembership.company_id==company_id,CompanyMembership.valid_to.is_(None)))
    if row:
        if employee is not None and row.employee_id is None:
            previous_account=row.account_id;row.account_id=None;row.employee_id=employee
            event(db,'MEMBERSHIP_IDENTITY_LINKED',actor,membership_id=row.id,employee_id=employee,previous_account_id=previous_account)
            db.flush()
        return row
    row=CompanyMembership(employee_id=employee,account_id=account,company_id=company_id)
    db.add(row);db.flush();event(db,'COMPANY_ASSIGN',actor,membership_id=row.id,employee_id=employee,account_id=account,company_id=company_id)
    return row


def membership_target_condition(db,employee_id=None,account_id=None):
    if employee_id is None:return CompanyMembership.account_id==account_id
    # Existing external-account memberships remain visible after explicit identity
    # linkage; a subsequent membership POST normalizes the same row, not a copy.
    related=[identity for identity in db.scalars(select(m.RFOneAccount.id))
             if directory.context_person_id(db,'RFONE_ACCOUNT',identity)==employee_id]
    return (CompanyMembership.employee_id==employee_id) | CompanyMembership.account_id.in_(related)


# -- REGISTRY_EFFECTIVE_DATE_001 ------------------------------------------------
# A role (and the company membership under it) has an EFFECTIVE start that a manager
# sets and can correct, separate from the day it was entered (`recorded_at`). The
# date a person picks is a local civil day at the restaurants (America/New_York),
# stored as that day's 00:00 local in UTC. Every correction is a ProfileEvent with
# the old and new day. Finalized Tips periods keep the results they were finalized
# with; a date reaching into one only produces a notice.
REGISTRY_TZ='America/New_York'


def _zone():
    from zoneinfo import ZoneInfo
    return ZoneInfo(REGISTRY_TZ)


def local_day(instant):
    """The local civil day of a stored instant, or None."""
    if instant is None:return None
    if instant.tzinfo is None:instant=instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(_zone()).date()


def effective_start(value):
    """A `YYYY-MM-DD` effective-from value as a UTC instant; None when empty (= now)."""
    from datetime import date
    if value in (None,''):return None
    if isinstance(value,datetime):return value
    try:day=value if isinstance(value,date) else date.fromisoformat(str(value).strip())
    except ValueError:raise ValueError('Enter a valid effective date.')
    if day>datetime.now(_zone()).date():raise ValueError('The effective date cannot be in the future.')
    return datetime.combine(day,datetime.min.time(),tzinfo=_zone()).astimezone(timezone.utc)


def _same_person_memberships(db,member):
    if member.employee_id is not None:
        condition=membership_target_condition(db,member.employee_id,None)
    else:
        condition=CompanyMembership.account_id==member.account_id
    return select(CompanyMembership).where(condition,CompanyMembership.company_id==member.company_id)


def role_chain(db,row):
    """The same role held without a break in the same membership: when only the area
    moved (REGISTRY_ROLE_AREA_001), the old row ends at the instant the new one starts.
    Returns [first, ..., row]; the first row carries the role's effective start."""
    chain=[row]
    while True:
        previous=db.scalar(select(RoleProfileAssignment).where(RoleProfileAssignment.membership_id==chain[0].membership_id,
            RoleProfileAssignment.role_id==chain[0].role_id,RoleProfileAssignment.valid_to==chain[0].valid_from,
            RoleProfileAssignment.id!=chain[0].id))
        if previous is None or previous in chain:return chain
        chain.insert(0,previous)


def _check_no_overlap(db,member,role_id,when,exclude_id=None):
    """An effective date cannot reach back into an earlier, already ended period of
    the same role for the same person in the same company."""
    ids=[v.id for v in db.scalars(_same_person_memberships(db,member))]
    query=select(RoleProfileAssignment).where(RoleProfileAssignment.membership_id.in_(ids),
        RoleProfileAssignment.role_id==role_id,RoleProfileAssignment.valid_to.is_not(None),RoleProfileAssignment.valid_to>when)
    excluded=set(exclude_id) if isinstance(exclude_id,(set,list,tuple)) else {exclude_id}
    for ended in db.scalars(query):
        if ended.id in excluded:continue
        role=db.get(m.RestaurantRole,role_id)
        raise ValueError(f'{role.name if role else "This role"} already has an earlier period that ended on {local_day(ended.valid_to).isoformat()}. Choose a date on or after that day.')


def _backdate_membership(db,member,when,actor=None):
    """A role cannot start before the person is in the company: move the membership back."""
    if member.valid_from is None or _aware(member.valid_from)<=when:return
    for ended in db.scalars(_same_person_memberships(db,member).where(CompanyMembership.valid_to.is_not(None),CompanyMembership.valid_to>when)):
        if ended.id==member.id:continue
        company=db.get(CompanyContext,member.company_id)
        raise ValueError(f'This person already had an earlier period in {company.name} that ended on {local_day(ended.valid_to).isoformat()}. Choose a date on or after that day.')
    before=local_day(member.valid_from);member.valid_from=when
    event(db,'MEMBERSHIP_EFFECTIVE_CHANGE',actor,membership_id=member.id,company_id=member.company_id,before=before.isoformat(),after=local_day(when).isoformat())


def _aware(instant):
    return instant if instant is None or instant.tzinfo is not None else instant.replace(tzinfo=timezone.utc)


def set_role_effective(db,assignment_id,effective_from,actor=None):
    """Correct when a role took effect. Logged with old and new day; the entered-on date never moves."""
    when=effective_start(effective_from)
    if when is None:raise ValueError('Enter the effective date.')
    row=db.scalar(select(RoleProfileAssignment).where(RoleProfileAssignment.id==assignment_id).with_for_update())
    if row is None:raise ValueError('Assignment not found.')
    chain=role_chain(db,row);row=chain[0]
    if local_day(row.valid_from)==local_day(when):return row
    if row.valid_to is not None and _aware(row.valid_to)<=when:raise ValueError(f'The effective date must be before {local_day(row.valid_to).isoformat()}, when this role ended or changed area.')
    member=db.get(CompanyMembership,row.membership_id)
    _check_no_overlap(db,member,row.role_id,when,exclude_id={v.id for v in chain})
    _backdate_membership(db,member,when,actor)
    before=local_day(row.valid_from);row.valid_from=when
    event(db,'ROLE_EFFECTIVE_CHANGE',actor,id=row.id,membership_id=row.membership_id,role_id=row.role_id,
          before=before.isoformat(),after=local_day(when).isoformat(),entered_on=local_day(row.recorded_at).isoformat() if row.recorded_at else None)
    db.flush()
    return row


def closed_tip_periods(db,company_id,when):
    """Finalized Tips periods of the company's restaurants that end after `when`.
    Their results stay as finalized; this is only for the notice to the manager."""
    company=db.get(CompanyContext,company_id)
    if company is None or company.legal_entity_id is None:return []
    from sqlalchemy import inspect as _inspect
    if not _inspect(db.get_bind()).has_table('tip_distribution_calculation_runs'):return []
    restaurants=[r.id for r in db.scalars(select(m.Restaurant).where(m.Restaurant.legal_entity_id==company.legal_entity_id))]
    if not restaurants:return []
    run=m.TipDistributionCalculationRun
    return list(db.scalars(select(run).where(run.restaurant_id.in_(restaurants),run.state==m.TIPS_RUN_STATE_FINAL,run.period_end>when).order_by(run.period_start)))


def closed_period_notice(db,company_id,when):
    runs=closed_tip_periods(db,company_id,when)
    if not runs:return None
    company=db.get(CompanyContext,company_id)
    def label(r):
        first=r.first_business_date or local_day(r.period_start);last=r.last_business_date or local_day(r.period_end)
        return f'{first.strftime("%b %d").replace(" 0"," ")} to {last.strftime("%b %d").replace(" 0"," ")}'
    periods=', '.join(label(r) for r in runs)
    return f'{company.name}: the date reaches into closed Tips periods ({periods}). Those stay as they were finalized; the new date counts from the next open period.'


def assign_role(db,*,membership_id,role_id,area_id=None,actor=None,effective_from=None):
    """`area_id` omitted: the area of the role in the membership's company (REGISTRY_ROLE_AREA_001).
    `effective_from` (REGISTRY_EFFECTIVE_DATE_001): the day the role took effect; omitted = now."""
    when=effective_start(effective_from)
    role = _lock_roles(db, {role_id}).get(role_id)
    member=db.scalar(select(CompanyMembership).where(CompanyMembership.id==membership_id).with_for_update())
    if member is None or member.valid_to is not None or not active(db.get(CompanyContext,member.company_id)):raise ValueError('Choose a current company membership.')
    person_target(db,f'employee:{member.employee_id}' if member.employee_id is not None else f'account:{member.account_id}')
    if area_id is None:
        area_id=company_role_area(db,member.company_id,role_id)
        if area_id is None or not active(db.get(m.OperationalArea,area_id)):
            company=db.get(CompanyContext,member.company_id)
            raise ValueError(f'{role.name if role else "Role"}: no area chosen in {company.name}. Choose it in Roles & Areas.')
    area=db.get(m.OperationalArea,area_id)
    pair=db.get(m.OperationalAreaRole,(area_id,role_id))
    if not active(role) or not active(area) or pair is None:raise ValueError('Choose an active role and one of its configured areas.')
    row=db.scalar(select(RoleProfileAssignment).where(RoleProfileAssignment.membership_id==member.id,
        RoleProfileAssignment.role_id==role_id,RoleProfileAssignment.area_id==area_id,RoleProfileAssignment.valid_to.is_(None)))
    if row:
        if when is not None:set_role_effective(db,row.id,when,actor)
        return row
    if when is not None:
        _check_no_overlap(db,member,role_id,when)
        _backdate_membership(db,member,when,actor)
    row=RoleProfileAssignment(membership_id=member.id,role_id=role_id,area_id=area_id)
    if when is not None:row.valid_from=when
    db.add(row);db.flush();event(db,'ROLE_ASSIGN',actor,id=row.id,membership_id=member.id,role_id=role_id,area_id=area_id,
        effective_from=local_day(row.valid_from).isoformat() if when is not None else None)
    return row


def withdraw(db,kind,identity,actor=None):
    model=CompanyMembership if kind=='membership' else RoleProfileAssignment if kind=='assignment' else None
    row=db.scalar(select(model).where(model.id==identity).with_for_update()) if model else None
    if row is None:raise ValueError('Assignment not found.')
    if row.valid_to is not None:return
    now=datetime.now(timezone.utc);row.valid_to=now
    if kind=='membership':
        for assignment in db.scalars(select(RoleProfileAssignment).where(RoleProfileAssignment.membership_id==identity,RoleProfileAssignment.valid_to.is_(None))):assignment.valid_to=now
    event(db,'PROFILE_WITHDRAW',actor,kind=kind,id=identity);db.flush()


def _target_condition(db,account_id):
    identity=directory.context_person_id(db,'RFONE_ACCOUNT',account_id)
    condition=CompanyMembership.account_id==account_id
    if identity is not None:condition=condition | (CompanyMembership.employee_id==identity)
    return condition,identity


def company_ids_for_account(db,account_id):
    account=db.get(m.RFOneAccount,account_id)
    if account is None or account.status!='ACTIVE':return set()
    if account.is_admin or account.is_owner:return set(db.scalars(select(CompanyContext.id).where(CompanyContext.active.is_(True))))
    condition,identity=_target_condition(db,account_id)
    if identity is not None and not directory.employee_is_active(db.get(m.Employee,identity),[]):return set()
    now=datetime.now(timezone.utc)
    return set(db.scalars(select(CompanyMembership.company_id).join(CompanyContext).where(condition,
        CompanyMembership.valid_from<=now,(CompanyMembership.valid_to.is_(None) | (CompanyMembership.valid_to>now)),CompanyContext.active.is_(True))))


def effective_permissions(db,account_id,*,company_id):
    """Fresh union; None retains only legacy direct grants, never all-company roles."""
    account=db.get(m.RFOneAccount,account_id)
    if account is None or account.status!='ACTIVE':return {}
    try:
        condition,identity=_target_condition(db,account_id)
    except ValueError:
        return {}  # Conflicting confirmed identities never receive effective grants.
    if identity is not None and not account.is_owner and not directory.employee_is_active(db.get(m.Employee,identity),[]):return {}
    management_area=False
    grants=[]
    for row in db.scalars(select(m.RFOneAccountDomainAccess).where(m.RFOneAccountDomainAccess.account_id==account_id,m.RFOneAccountDomainAccess.enabled.is_(True))):
        items=list(db.scalars(select(m.RFOneAccountDomainItemAccess.item_code).where(m.RFOneAccountDomainItemAccess.account_id==account_id,m.RFOneAccountDomainItemAccess.domain_code==row.domain_code)))
        grants.append((row.domain_code,row.scope,row.role_code,items,'Direct'))
    if company_id is not None:
        now=datetime.now(timezone.utc)
        query=select(RolePermission,m.RestaurantRole.name,m.OperationalArea.name).select_from(
            RoleProfileAssignment).join(m.RestaurantRole,m.RestaurantRole.id==RoleProfileAssignment.role_id).outerjoin(
            RolePermission,RolePermission.role_id==RoleProfileAssignment.role_id).join(CompanyMembership,
            CompanyMembership.id==RoleProfileAssignment.membership_id).join(CompanyContext,
            CompanyContext.id==CompanyMembership.company_id).join(m.OperationalArea,
            m.OperationalArea.id==RoleProfileAssignment.area_id).join(m.OperationalAreaRole,
            (m.OperationalAreaRole.operational_area_id==RoleProfileAssignment.area_id)&(m.OperationalAreaRole.restaurant_role_id==RoleProfileAssignment.role_id)).where(
                condition,CompanyMembership.company_id==company_id,CompanyContext.active.is_(True),
                CompanyMembership.valid_from<=now,(CompanyMembership.valid_to.is_(None)|(CompanyMembership.valid_to>now)),
                RoleProfileAssignment.valid_from<=now,(RoleProfileAssignment.valid_to.is_(None)|(RoleProfileAssignment.valid_to>now)),
                m.RestaurantRole.active.is_not(False),m.OperationalArea.active.is_not(False))
        for row,name,area in db.execute(query):
            if row is not None:
                grants.append((row.domain_code,row.scope,row.role_code,row.items,name))
            if (area or '').strip().casefold() == 'management':
                management_area=True
    result={};rank={'':0,'student':1,'trainer':2,'admin':3}
    for code,scope,level,items,provenance in grants:
        if scope=='SELECTED' and not items:continue
        original_level=level
        level=(level or '').strip().lower()
        current=result.setdefault(code,{'scope':'SELECTED','role_code':None,'items':set(),'sources':set()})
        if scope=='ALL':current['scope']='ALL'
        current['items'].update(items);current['sources'].add(provenance)
        if rank.get(level,0)>rank.get(current['role_code'] or '',0):current['role_code']=level or None
        elif current['role_code'] is None and level:current['role_code']=level if level in rank else original_level
    # Personal tasks and read-only team visibility do not confer manager authority.
    if account.is_owner or management_area or result.get('MANAGEMENT',{}).get('role_code')=='admin':
        training=result.setdefault('TRAINING',dict(items=set(),sources=set(),role_code=None))
        training['scope']='ALL'
        if training['role_code']!='admin':
            training['role_code']='trainer'
        training['implicit_trainer']=True
        training['sources'].add('Owner' if account.is_owner else 'Management')
    return result


def effective_access_rows(db,account_id):
    return [SimpleNamespace(id=None,account_id=account_id,domain_code=code,enabled=True,scope=value['scope'],role_code=value['role_code'])
            for code,value in effective_permissions(db,account_id,company_id=company_context.get()).items()]


def effective_item_rows(db,account_id):
    return {code:set(value['items']) for code,value in effective_permissions(db,account_id,company_id=company_context.get()).items()}


def employee_scope_ids(db,account):
    """Legacy explicit Directory grants stay global; profile-only access is company-scoped."""
    if account.is_admin or account.is_owner:return None
    direct=db.scalar(select(m.RFOneAccountDomainAccess.id).where(m.RFOneAccountDomainAccess.account_id==account.id,
        m.RFOneAccountDomainAccess.domain_code=='EMPLOYEES',m.RFOneAccountDomainAccess.enabled.is_(True)))
    if direct:return None
    company=company_context.get()
    if company not in company_ids_for_account(db,account.id):return set()
    now=datetime.now(timezone.utc)
    return set(db.scalars(select(CompanyMembership.employee_id).where(CompanyMembership.company_id==company,
        CompanyMembership.employee_id.is_not(None),CompanyMembership.valid_from<=now,
        (CompanyMembership.valid_to.is_(None)|(CompanyMembership.valid_to>now)))))


def seed_companies(db):
    """Reference existing legal entities; RFGroup is explicitly an operating group."""
    existing=set(db.scalars(select(CompanyContext.legal_entity_id)))
    labels={'RF-Winter Park':'WP','RF-Mount Dora':'MD'}
    for entity in db.scalars(select(m.LegalEntity)):
        if entity.id not in existing:db.add(CompanyContext(name=labels.get(entity.legal_name,entity.legal_name),kind='COMPANY',legal_entity_id=entity.id,active=entity.status=='ACTIVE'))
    if db.scalar(select(CompanyContext.id).where(func.lower(CompanyContext.name)=='rfgroup')) is None:
        db.add(CompanyContext(name='RFGroup',kind='GROUP',active=True))
    db.flush()


_CONTACT_UNSET=object()

def _contact(value,limit,label):
    value=(value or '').strip()
    if len(value)>limit or any(ord(char)<32 for char in value):raise ValueError(f'Invalid {label}.')
    if value and label=='email':
        import re
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',value):raise ValueError('Enter a valid email address.')
    return value or None

def set_clover_role_choices(db,members,desired,clover_roles,actor=None):
    """PR #50, Product Owner 2026-12-17: the role chosen for Clover per company (= per site). `clover_roles`
    maps company id -> role id or '' (no choice); a company missing from it keeps its choice. A choice must be
    one of the person's roles at that company; a choice whose role is no longer assigned there is cleared."""
    clover_roles={int(k):v for k,v in (clover_roles or {}).items()}
    for company_id,member in members.items():
        roles={role_id for c,role_id in desired if c==company_id}
        before=member.clover_role_id
        if company_id in clover_roles:
            value=clover_roles[company_id]
            after=int(value) if value not in (None,'') else None
            if after is not None and after not in roles:raise ValueError('The role chosen for Clover must be one of the roles of that company.')
        else:
            after=before if before in roles else None
        if after!=before:
            member.clover_role_id=after
            event(db,'CLOVER_ROLE_CHOICE',actor,membership_id=member.id,employee_id=member.employee_id,
                  company_id=company_id,before_role_id=before,role_id=after)


def save_person_profile(db,target,*,name,company_ids,assignments,actor=None,email=_CONTACT_UNSET,phone=_CONTACT_UNSET,clover_roles=None):
    """Atomic editor; preserve ended history and central identity, no POS writes."""
    employee,account=person_target(db,target)
    name=_name(name)
    if email is not _CONTACT_UNSET:email=_contact(email,255,'email')
    if phone is not _CONTACT_UNSET:phone=_contact(phone,64,'phone')
    company_ids={int(v) for v in company_ids}
    if not isinstance(assignments,list):raise ValueError('Invalid role assignments.')
    # REGISTRY_ROLE_AREA_001: a row is (company, role); the area comes from the
    # role in that company. On save every kept assignment takes the role's
    # current area in its own company (old row closed, new row opened); when the
    # role has no usable area there, the assignment keeps the area it has.
    desired=set();effective={}
    for row in assignments:
        if not isinstance(row,dict):raise ValueError('Invalid role assignment.')
        key=(int(row['company_id']),int(row['role_id']))
        if key[0] not in company_ids:raise ValueError('Each role must belong to a selected company.')
        desired.add(key)
        # REGISTRY_EFFECTIVE_DATE_001: optional "Effective from" day per role row.
        when=effective_start(row.get('effective_from'))
        if when is not None:effective[key]=when
    notices=[]
    roles = _lock_roles(db, {role_id for _, role_id in desired})
    if employee is not None:
        normalize_linked_memberships(db,employee,actor)
    condition=membership_target_condition(db,employee,account)
    current=list(db.scalars(select(CompanyMembership).where(condition,CompanyMembership.valid_to.is_(None))
                            .order_by(CompanyMembership.id).with_for_update()))
    current_companies={v.company_id for v in current}
    for company_id in company_ids-current_companies:
        if not active(db.get(CompanyContext,company_id)):raise ValueError('Choose an active company.')
    for member in current:
        if member.company_id not in company_ids:withdraw(db,'membership',member.id,actor)
    members={v.company_id:v for v in current if v.company_id in company_ids}
    for company_id in company_ids-current_companies:members[company_id]=membership(db,target,company_id,actor)
    for company_id,member in members.items():
        existing=list(db.scalars(select(RoleProfileAssignment).where(RoleProfileAssignment.membership_id==member.id,RoleProfileAssignment.valid_to.is_(None))))
        existing_keys={(company_id,v.role_id) for v in existing}
        for row in existing:
            if (company_id,row.role_id) not in desired:withdraw(db,'assignment',row.id,actor);continue
            when=effective.get((company_id,row.role_id))
            if when is not None and local_day(role_chain(db,row)[0].valid_from)!=local_day(when):
                set_role_effective(db,row.id,when,actor);notices.append((company_id,when))
            if not active(roles.get(row.role_id)):
                continue
            area_id=company_role_area(db,company_id,row.role_id)
            if area_id is not None and area_id!=row.area_id and active(db.get(m.OperationalArea,area_id)):
                withdraw(db,'assignment',row.id,actor)
                # Same role, new area: the new row starts at the exact instant the old one
                # ended, so the role keeps one effective start (role_chain).
                assign_role(db,membership_id=member.id,role_id=row.role_id,area_id=area_id,actor=actor,effective_from=_aware(row.valid_to))
        for key in sorted(desired-existing_keys):
            if key[0]==company_id:
                assign_role(db,membership_id=member.id,role_id=key[1],actor=actor,effective_from=effective.get(key))
                if key in effective:notices.append((company_id,effective[key]))
    set_clover_role_choices(db,members,desired,clover_roles,actor)
    record=db.get(m.Employee,employee) if employee is not None else db.get(m.RFOneAccount,account)
    if employee is not None:
        directory.update_management(db,record,display_name=name,custom_id=record.custom_id,active=record.active,account_id=actor,
            email=record.email if email is _CONTACT_UNSET else email,phone=record.phone if phone is _CONTACT_UNSET else phone)
    else:
        contact_before={'email':record.contact_email,'phone':record.contact_phone}
        if email is not _CONTACT_UNSET:record.contact_email=email
        if phone is not _CONTACT_UNSET:record.contact_phone=phone
        if email is not _CONTACT_UNSET or phone is not _CONTACT_UNSET:event(db,'EXTERNAL_CONTACT_UPDATE',actor,account_id=account,before=contact_before,after={'email':record.contact_email,'phone':record.contact_phone})
        before=record.display_name;record.display_name=name
        event(db,'ACCOUNT_NAME_UPDATE',actor,account_id=account,before=before,name=name)
    event(db,'PERSON_PROFILE_SAVE',actor,target=target,company_ids=sorted(company_ids))
    db.flush()
    # One notice per company, from the earliest date set there.
    earliest={}
    for company_id,when in notices:earliest[company_id]=min(when,earliest.get(company_id,when))
    return [text_ for text_ in (closed_period_notice(db,c,w) for c,w in sorted(earliest.items())) if text_]


def clover_record_without_card(db,name):
    """The Clover record of a person who has no Registry card yet, found by name (also the name Clover shows).
    New person must use it: a second record has no Clover login, so Tips cannot see the role on the shifts
    (Giulia Pagliaro, 10 Dec 2026). None when no such record exists; more than one same-name record is refused."""
    key=directory._normalized(name)
    if not key:return None
    tokens=' '.join(sorted(key.split()))
    names=defaultdict(set)
    for link in db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id.is_not(None))):
        names[link.employee_id].add(directory._normalized((link.snapshot or {}).get('name')))
    if not names:return None
    carded=set(db.scalars(select(CompanyMembership.employee_id).where(CompanyMembership.employee_id.is_not(None))))
    found=[]
    for person in db.scalars(directory.canonical_employees().where(m.Employee.id.in_(list(names)))):
        if person.id in carded:continue
        own={directory._normalized(person.display_name),*names[person.id]}-{''}
        if any(other==key or ' '.join(sorted(other.split()))==tokens for other in own):found.append(person)
    if len(found)>1:
        raise ValueError(f'More than one Clover record is named {_name(name)}. Link the right one from Clover identities instead of creating a new person.')
    return found[0] if found else None


class SameCloverRecordQuestion(ValueError):
    """New person found one Clover record with the same name and no card. A name alone never decides
    (HIRE_FLOW_001: on a name-only match the person in charge chooses), so the manager answers."""


class RegistryDuplicateQuestion(ValueError):
    """REGISTRY_ADD_PERSON_001: Add person found Registry cards with the same full name, email or phone, in any
    site. Nothing is merged or created until the manager opens the existing person or confirms a different one."""
    def __init__(self,message,matches):
        super().__init__(message)
        self.matches=matches


def _phone_digits(value):
    import re
    digits=re.sub(r'\D','',value or '')
    return digits[-10:] if len(digits)>=7 else ''


def same_name_and_contact(matched):
    return 'name' in matched and ('email' in matched or 'phone' in matched)


def _clover_sites(db,card_id):
    """Where a card with no company membership exists: the Clover sites with a present link, with the Clover roles."""
    out=[]
    for link,site in db.execute(select(m.EmployeeCloverLink,m.Location.name).join(m.Location,m.Location.id==m.EmployeeCloverLink.location_id)
            .where(m.EmployeeCloverLink.employee_id==card_id,m.EmployeeCloverLink.state=='PRESENT').order_by(m.EmployeeCloverLink.id)):
        roles=sorted({(r.get('name') or '').strip() for r in ((link.snapshot or {}).get('roles') or []) if isinstance(r,dict)}-{''})
        out.append({'site':f'{site} (Clover)','roles':roles,'clover_only':True})
    return out


def registry_duplicates(db,*,name,email=None,phone=None,exclude=()):
    """Registry cards (any site, current or dismissed; merged cards excluded) that may be the person being added:
    same normalized full name (word order ignored), same email or same phone (email compared without case). Read-only.
    REGISTRY_DUPLICATE_CLOVER_ONLY_001 (18 Dec 2026): a card the nightly Clover auto-filing made, with a Clover link and
    no company membership yet, is a card too (Alexus Beyer, Isabelle Kopp, Giulia Pagliaro got a second card and a
    second Clover employee because it was not shown). Its sites are the Clover sites where it is present."""
    key=directory._normalized(name)
    tokens=sorted(key.split())
    mail=(email or '').strip().casefold() if isinstance(email,str) else ''
    digits=_phone_digits(phone) if isinstance(phone,str) else ''
    if not (key or mail or digits):return []
    carded=set(db.scalars(select(CompanyMembership.employee_id).where(CompanyMembership.employee_id.is_not(None))))
    companies={c.id:c.name for c in db.scalars(select(CompanyContext))}
    found=[]
    for card in db.scalars(directory.canonical_employees().order_by(m.Employee.display_name,m.Employee.id)):
        if card.id in exclude:continue
        own=directory._normalized(card.display_name)
        matched=[]
        if key and (own==key or sorted(own.split())==tokens):matched.append('name')
        if mail and (card.email or '').strip().casefold()==mail:matched.append('email')
        if digits and _phone_digits(card.phone)==digits:matched.append('phone')
        if not matched:continue
        sites=[]
        for member in db.scalars(select(CompanyMembership).where(CompanyMembership.employee_id==card.id,CompanyMembership.valid_to.is_(None)).order_by(CompanyMembership.id)):
            roles=sorted(db.scalars(select(m.RestaurantRole.name).join(RoleProfileAssignment,RoleProfileAssignment.role_id==m.RestaurantRole.id)
                .where(RoleProfileAssignment.membership_id==member.id,RoleProfileAssignment.valid_to.is_(None))))
            sites.append({'site':companies.get(member.company_id,str(member.company_id)),'roles':roles})
        if card.id not in carded:sites=_clover_sites(db,card.id)
        dismissed=card.active is False or getattr(card,'dismissed_at',None) is not None
        found.append({'key':f'employee:{card.id}','id':card.id,'name':card.display_name or '','email':card.email or '','phone':card.phone or '',
                      'sites':sites,'dismissed':dismissed,'matched':matched})
    return found


def card_for_create_token(db,token):
    """The card created by an earlier submission of the same Add person token, or None."""
    if not token:return None
    return db.scalar(select(RegistryCreateRequest.employee_id).where(RegistryCreateRequest.token==token))


class CreateTokenAlreadyUsed(ValueError):
    """The same Add person submission was saved by a request that committed while this one waited."""


def _valid_create_token(token):
    """None when the form sent none. A value longer than the column or with control characters (the modal sends
    a UUID) is refused before anything is read or stored."""
    token=(token or '').strip()
    if not token:return None
    if len(token)>64 or any(ord(char)<32 or ord(char)==127 for char in token):raise ValueError('Invalid form: reopen Add person and try again.')
    return token


def _claim_create_token(db,token,actor):
    """Insert the token first: a second submission of the same token blocks on the primary key until the first
    commits, then fails with IntegrityError and the caller returns the first card instead of creating another."""
    token=_valid_create_token(token)
    if not token:return None
    request=RegistryCreateRequest(token=token,account_id=actor)
    db.add(request);db.flush()
    return request


# REGISTRY_CLOVER_DUPLICATION_FIX_001 (Product Owner, 2026-12-18). Two Add person requests for the same person
# with different tokens (two managers, two windows) must not both pass the duplicate check. Each request first
# takes one transaction lock per identity key (normalized full name with word order ignored, email, phone
# digits), in ascending order so two requests never wait on each other in a cycle, and only then reads Registry.
# The second request waits for the first to commit and then sees its card. On PostgreSQL (shared and production)
# the locks are pg_advisory_xact_lock: held across processes and workers, released at commit or rollback.
# SQLite (local only) takes its database write lock instead. Nothing is unique on the name: namesakes stay allowed.
def identity_keys(name,email=None,phone=None):
    keys=[]
    key=directory._normalized(name)
    if key:keys.append('name:'+' '.join(sorted(key.split())))
    mail=(email or '').strip().casefold() if isinstance(email,str) else ''
    if mail:keys.append('email:'+mail)
    digits=_phone_digits(phone) if isinstance(phone,str) else ''
    if digits:keys.append('phone:'+digits)
    return keys


def _lock_number(key):
    import hashlib
    return int.from_bytes(hashlib.sha256(('rfone-registry-identity:'+key).encode('utf-8')).digest()[:8],'big',signed=True)


def lock_registry_identity(db,keys):
    dialect=db.get_bind().dialect.name
    if dialect=='postgresql':
        for number in sorted({_lock_number(key) for key in keys}):
            db.execute(text('SELECT pg_advisory_xact_lock(:number)'),{'number':number})
    elif dialect=='sqlite':
        db.execute(text('UPDATE registry_person_create_requests SET token=token WHERE 1=0'))


def identity_fingerprint(card):
    """What an explicit "different person" answer was given for: it no longer applies once the card's name,
    email or phone changes (REGISTRY_CLOVER_DUPLICATION_FIX_001, case E)."""
    import hashlib
    keys=identity_keys(getattr(card,'display_name',None),getattr(card,'email',None),getattr(card,'phone',None))
    return hashlib.sha256('|'.join(keys).encode('utf-8')).hexdigest()[:32]


def create_profile_person(db,*,name,company_ids,assignments,actor=None,email=_CONTACT_UNSET,phone=_CONTACT_UNSET,same_clover_record=None,clover_roles=None,create_token=None,duplicate_decision=None):
    create_token=_valid_create_token(create_token)
    # REGISTRY_CLOVER_DUPLICATION_FIX_001: lock this identity before any check; every read below sees the cards
    # committed by a simultaneous Add person of the same person, whatever its token (or with none).
    lock_registry_identity(db,identity_keys(name,email if isinstance(email,str) else None,phone if isinstance(phone,str) else None))
    if create_token and card_for_create_token(db,create_token) is not None:
        raise CreateTokenAlreadyUsed('This Add person was already saved.')
    # Recheck even when a previous form explicitly confirmed a namesake or an uncarded Clover record.
    duplicates=registry_duplicates(db,name=name,email=email if isinstance(email,str) else None,
                                   phone=phone if isinstance(phone,str) else None)
    existing=clover_record_without_card(db,name)
    # The uncarded Clover record found by name is answered by the "same person?" question below (Yes puts the card
    # on it), unless the manager already said it is someone else: then name and contact matching it still block.
    asked=existing.id if existing is not None and same_clover_record!='no' else None
    exact=[match for match in duplicates if same_name_and_contact(match['matched']) and match['id']!=asked]
    if exact:
        import os
        for match in exact:
            match['blocked']=True
        raise RegistryDuplicateQuestion(
            'Nome e recapito coincidono. Apri la scheda esistente o correggi i dati.' if os.environ.get('RFONE_UI_LANGUAGE')=='it' else
            'Name and contact match. Open the existing card or correct the details.', exact)
    if existing is not None and same_clover_record not in ('yes','no'):
        import os
        it=os.environ.get('RFONE_UI_LANGUAGE')=='it'
        raise SameCloverRecordQuestion(
            f'In Clover c\'è già {_name(name)}, senza scheda Registry. È la stessa persona? Sì: la scheda va su quel record Clover. No: si crea una persona nuova.' if it else
            f'{_name(name)} is already in Clover, with no Registry card. Is this the same person? Yes: the card goes on that Clover record. No: a new person is created.')
    answered=set()
    if existing is not None and same_clover_record=='no':
        # The manager said it is someone else with the same name: a new person, and the answer is recorded.
        directory._event(db,'REGISTRY_NEW_PERSON_NOT_CLOVER_RECORD',employee_id=existing.id,account_id=actor,details={'name':_name(name)})
        answered.add(existing.id)
        existing=None
    if existing is not None:
        # The manager confirmed it is the same person: the card goes on that Clover record, never on a second one.
        request=_claim_create_token(db,create_token,actor)
        if request is not None:request.employee_id=existing.id
        ensure_profile_account(db,f'employee:{existing.id}',actor)
        directory._event(db,'REGISTRY_CARD_ON_CLOVER_RECORD',employee_id=existing.id,account_id=actor,details={'name':_name(name)})
        notices=save_person_profile(db,f'employee:{existing.id}',name=name,company_ids=company_ids,assignments=assignments,actor=actor,email=email,phone=phone,clover_roles=clover_roles)
        existing.registry_notices=[f'{_name(name)} was already in Clover: the card was added to that record, not created twice.',*(notices or [])]
        return existing
    # REGISTRY_ADD_PERSON_001: possible duplicates anywhere in Registry (name, email, phone). Never merged;
    # a new card only after the manager's explicit "Different person", recorded in the new card's history.
    # The Clover record just answered "No, someone else" is not asked about a second time.
    if any(d['id'] not in answered for d in duplicates) and duplicate_decision!='different':
        import os
        it=os.environ.get('RFONE_UI_LANGUAGE')=='it'
        raise RegistryDuplicateQuestion(
            'Possibile doppione: in Registry ci sono già persone con lo stesso nome, email o telefono. Apri la persona esistente oppure conferma che è una persona diversa.' if it else
            'Possible duplicate: Registry already has people with the same name, email or phone. Open the existing person, or confirm that this is a different person.',
            duplicates)
    request=_claim_create_token(db,create_token,actor)
    person=directory.create_person(db,display_name=_name(name),account_id=actor)
    if request is not None:request.employee_id=person.id
    if duplicates:
        directory._event(db,'REGISTRY_DUPLICATE_CONFIRMED',employee_id=person.id,account_id=actor,details={
            'name':_name(name),'possible_duplicates':[{'employee_id':d['id'],'name':d['name'],'matched':d['matched']} for d in duplicates]})
    if hasattr(directory,'ensure_employee_account'):
        directory.ensure_employee_account(db,person)
    else:
        from uuid import uuid4
        account=m.RFOneAccount(username='employee-'+uuid4().hex,display_name=person.display_name,password_hash='!',status='INACTIVE',is_admin=False,is_owner=False,session_version=1)
        db.add(account);db.flush()
        db.add(m.EmployeeContextLink(employee_id=person.id,rfone_account_id=account.id));db.flush()
    person.registry_notices=save_person_profile(db,f'employee:{person.id}',name=name,company_ids=company_ids,assignments=assignments,actor=actor,email=email,phone=phone,clover_roles=clover_roles)
    if duplicates:
        # Case E: the answer covers exactly the cards examined, for this name, email and phone only.
        directory._event(db,'REGISTRY_DUPLICATE_IDENTITY',employee_id=person.id,account_id=actor,details={
            'registry_ids':sorted(d['id'] for d in duplicates),'identity':identity_fingerprint(person)})
    return person


def dismiss_profile_person(db,target,*,dismissal_date,actor=None):
    from datetime import date
    try:
        day=date.fromisoformat(dismissal_date or '')
    except (ValueError,TypeError):raise ValueError('Enter a valid dismissal date.')
    if day>datetime.now(timezone.utc).date():raise ValueError('Dismissal date cannot be in the future.')
    employee,account=person_target(db,target)
    if employee is None:raise ValueError('Dismiss person applies to employees, not external accounts.')
    person=db.scalar(select(m.Employee).where(m.Employee.id==employee).with_for_update())
    from .dismissed_history import archive
    archive(db, employee, actor, day.isoformat())
    person.active=False
    if hasattr(person,'dismissed_at'):person.dismissed_at=datetime.combine(day,datetime.min.time(),tzinfo=timezone.utc)
    if hasattr(person,'directory_eligible'):person.directory_eligible=True
    directory._event(db,'DISMISSED',employee_id=employee,account_id=actor,details={'dismissal_date':day.isoformat(),'reason':'MANUAL_RF1'})
    protected=[]
    for linked in db.scalars(select(m.RFOneAccount)):
        if directory.context_person_id(db,'RFONE_ACCOUNT',linked.id)!=employee:continue
        if linked.is_owner:
            protected.append(linked.id)
            directory._event(db,'OWNER_ACCESS_PROTECTED',employee_id=employee,account_id=actor,details={'account_id':linked.id})
        else:
            linked.status='INACTIVE';linked.session_version=(linked.session_version or 0)+1
    event(db,'PERSON_DISMISSED',actor,employee_id=employee,dismissal_date=day.isoformat(),owner_accounts_protected=protected)
    db.flush()


def ensure_profile_account(db,target,actor=None):
    employee,account_id=person_target(db,target)
    if account_id is not None:return db.get(m.RFOneAccount,account_id)
    person=db.scalar(select(m.Employee).where(m.Employee.id==employee).with_for_update())
    linked=[a for a in db.scalars(select(m.RFOneAccount)) if directory.context_person_id(db,'RFONE_ACCOUNT',a.id)==employee]
    if len(linked)>1:raise ValueError('Resolve multiple linked accounts in Employee Directory first.')
    if linked:return linked[0]
    if hasattr(directory,'ensure_employee_account'):return directory.ensure_employee_account(db,person)
    from uuid import uuid4
    account=m.RFOneAccount(username='employee-'+uuid4().hex,display_name=person.display_name,password_hash='!',status='INACTIVE',is_admin=False,is_owner=False,session_version=1)
    db.add(account);db.flush();db.add(m.EmployeeContextLink(employee_id=employee,rfone_account_id=account.id));db.flush()
    event(db,'ACCOUNT_PROVISIONED',actor,employee_id=employee,account_id=account.id)
    return account


def has_additional_role_access(db, employee_id, account_id=None):
    """Check all sites before activation or attachment, even for an inactive login."""
    target = CompanyMembership.employee_id == employee_id
    if account_id is not None:
        target = target | (CompanyMembership.account_id == account_id)
    now = datetime.now(timezone.utc)
    # Include scheduled grants. An invitation must not unlock them later either.
    grants = select(RolePermission.domain_code, RolePermission.role_code).join(
        RoleProfileAssignment, RoleProfileAssignment.role_id == RolePermission.role_id).join(
        CompanyMembership, CompanyMembership.id == RoleProfileAssignment.membership_id).where(
            target, CompanyMembership.valid_to.is_(None) | (CompanyMembership.valid_to > now),
            RoleProfileAssignment.valid_to.is_(None) | (RoleProfileAssignment.valid_to > now))
    return any(domain != 'TRAINING' or role != 'student' for domain, role in db.execute(grants))


def unused_employee_login(db, account):
    """Explicit access decisions (even disabled ones) and identity links require review."""
    from .people_registry import PersonAccountLink

    if not _placeholder_credentials(account):
        return False
    for column in (m.RFOneAccountDomainAccess.account_id, m.RFOneAccountDomainItemAccess.account_id,
                   m.RFOneTrainingIdentityLink.rfone_account_id, PersonAccountLink.account_id):
        if db.scalar(select(column).where(column == account.id).limit(1)) is not None:
            return False
    return True


def _placeholder_credentials(account):
    """Only the inert login created by create_profile_person, never a disabled user."""
    import re
    return (account.status == 'INACTIVE' and account.password_hash == '!'
            and re.fullmatch(r'employee-[0-9a-f]{32}', account.username) is not None
            and not (account.is_admin or account.is_owner or account.email or account.email_verified_at)
            and account.session_version == 1)


class RegistrySyncJob(m.Base):
    __tablename__ = 'registry_sync_jobs'
    id = Column(Integer, primary_key=True)
    card = Column(Integer, nullable=False, index=True)
    actor = Column(Integer, nullable=False)
    companies = Column(JSON, nullable=False)
    result = Column(JSON(none_as_null=True))
