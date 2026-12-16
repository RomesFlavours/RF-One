"""Review actual incoming database references before removing a mistaken Registry card."""
from sqlalchemy import column, inspect, select, table

from . import access_profiles as profiles, employee_directory as directory, models as m


def incoming(db, targets):
    """Include even unmapped tables and ON DELETE CASCADE relationships."""
    inspector = inspect(db.connection())
    for (_, name), keys in inspector.get_multi_foreign_keys().items():
        for key in keys:
            parent = key['referred_table']
            ids = targets.get(parent)
            if not ids:
                continue
            if key['referred_columns'] != ['id']:
                raise ValueError(f'Cannot verify {name}. Deletion blocked.')
            field = key['constrained_columns'][0]
            ref = table(name, column(field))
            if db.scalar(select(1).select_from(ref).where(ref.c[field].in_(ids)).limit(1)):
                yield parent, name, field


def review(db, employee):
    """Called with a locked employee. Lock removable children before checking their dependants."""
    eid = employee.id
    reasons = set()
    if employee.source_employee_id or employee.source_system_id or employee.location_id:
        reasons.add('External employee or location record (Clover)')
    if employee.active is False:
        reasons.add('Dismissal history')
    members = list(db.scalars(select(profiles.CompanyMembership).where(
        profiles.CompanyMembership.employee_id == eid).order_by(profiles.CompanyMembership.id).with_for_update()))
    roles = list(db.scalars(select(profiles.RoleProfileAssignment).where(
        profiles.RoleProfileAssignment.membership_id.in_([x.id for x in members]))
        .order_by(profiles.RoleProfileAssignment.id).with_for_update()))
    if any(row.valid_to is not None for row in members + roles):
        reasons.add('Company or role history')
    links = list(db.scalars(select(m.EmployeeContextLink).where(
        m.EmployeeContextLink.employee_id == eid).with_for_update()))
    placeholders = []
    for link in links:
        if link.rfone_account_id is None:
            reasons.add(next(label for label, (_, field, _) in directory.CONTEXTS.items()
                             if getattr(link, field) is not None).replace('_', ' ').title() + ' link')
            continue
        login = db.get(m.RFOneAccount, link.rfone_account_id, with_for_update=True)
        if login and profiles.unused_employee_login(login):
            placeholders.append(login)
        else:
            reasons.add('RF-One user account')

    events = list(db.scalars(select(m.EmployeeDirectoryEvent).where(
        m.EmployeeDirectoryEvent.employee_id == eid).order_by(m.EmployeeDirectoryEvent.id).with_for_update()))
    for event in events:
        if event.link_id or event.action not in {'RF1_CREATE', 'MANAGEMENT', 'REVIEW'}:
            reasons.add('Directory history: ' + event.action)
    removable = [roles, members, links, placeholders]
    targets = {'employees': [eid]}
    for group in removable:
        if group:
            targets[group[0].__tablename__] = [row.id for row in group]
    allowed = {
        ('employees', 'employee_context_links', 'employee_id'),
        ('employees', 'employee_directory_events', 'employee_id'),
        ('employees', 'rfone_person_company_memberships', 'employee_id'),
        ('rfone_person_company_memberships', 'rfone_role_profile_assignments', 'membership_id'),
        ('rfone_accounts', 'employee_context_links', 'rfone_account_id'),
    }
    for parent, name, field in incoming(db, targets):
        if (parent, name, field) not in allowed:
            reasons.add(name.replace('_', ' ').capitalize())
    companies = []
    for member in members:
        company = db.get(profiles.CompanyContext, member.company_id)
        assignments = [dict(id=row.role_id, name=db.get(m.RestaurantRole, row.role_id).name,
                            area=db.get(m.OperationalArea, row.area_id).name)
                       for row in roles if row.membership_id == member.id]
        companies.append(dict(id=company.id, name=company.name, roles=assignments))
    summary = dict(employee_id=eid, name=employee.display_name, companies=companies,
                   records=targets, retained_events=[x.id for x in events])
    return summary, sorted(reasons), removable, events


def remove(db, employee, actor, confirmed):
    if not actor or actor.status != 'ACTIVE' or not (actor.is_admin or actor.is_owner):
        raise PermissionError('Registry administrator required.')
    summary, reasons, groups, events = review(db, employee)
    if reasons or summary != confirmed:
        raise ValueError('The record changed. Review deletion again. ' + ', '.join(reasons))
    # Keep original audit payloads. Preserve the former key without a dangling FK.
    for event in events:
        event.details = {**event.details, 'deleted_employee_id': employee.id}
        event.employee_id = None
    profiles.event(db, 'EMPLOYEE_DELETED', actor.id, employee_id=employee.id)
    directory._event(db, 'RF1_DELETE', account_id=actor.id, details=summary)
    db.flush()
    for group in groups:
        for row in group:
            db.delete(row)
        db.flush()
    db.delete(employee)
    db.flush()
