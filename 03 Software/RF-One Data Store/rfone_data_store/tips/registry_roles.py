"""Registry roles as Tips facts (TIPS_FROM_REGISTRY_001).

Registry (Roles & Areas, person cards) is where a person's role is decided. A role
assigned there applies to every Restaurant of that company (company legal entity =
Restaurant legal entity). From the moment a person's first Registry role starts at a
Restaurant, Registry is the only role source Tips uses for that person there: the
older facts (EmployeeAssignment rows, Clover role observations) only cover the time
before it, so past calculations are unchanged. Read only.
"""
from datetime import timezone
from types import SimpleNamespace

from sqlalchemy import inspect, select

from .. import models as m


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def registry_assignments(session, restaurant_id):
    """Assignment-like rows (employee_id, restaurant_role_id, location_id=None, valid_from, valid_to)
    for every Registry role of a person whose company owns this Restaurant."""
    from .. import access_profiles as profiles
    restaurant = session.get(m.Restaurant, restaurant_id)
    if restaurant is None or restaurant.legal_entity_id is None:
        return []
    if not inspect(session.get_bind()).has_table(profiles.RoleProfileAssignment.__tablename__):
        return []
    assignment, member, company = profiles.RoleProfileAssignment, profiles.CompanyMembership, profiles.CompanyContext
    rows = []
    for row, employee_id, member_from, member_to in session.execute(
        select(assignment, member.employee_id, member.valid_from, member.valid_to)
        .join(member, member.id == assignment.membership_id)
        .join(company, company.id == member.company_id)
        .where(company.legal_entity_id == restaurant.legal_entity_id, member.employee_id.is_not(None))
        .order_by(assignment.id)
    ):
        start = max(_utc(row.valid_from), _utc(member_from))
        ends = [_utc(at) for at in (row.valid_to, member_to) if at is not None]
        end = min(ends) if ends else None
        if end is not None and end <= start:
            continue
        rows.append(SimpleNamespace(
            id=None, employee_id=employee_id, restaurant_id=restaurant_id, restaurant_role_id=row.role_id,
            operational_area_id=row.area_id, location_id=None, valid_from=start, valid_to=end,
            assignment_source="REGISTRY"))
    return rows


def merge(legacy, registry):
    """(assignments, registry_from): Registry rows plus the legacy rows clipped to end
    where the person's Registry roles begin. registry_from = employee_id -> first Registry instant."""
    registry_from = {}
    for row in registry:
        current = registry_from.get(row.employee_id)
        registry_from[row.employee_id] = row.valid_from if current is None else min(current, row.valid_from)
    merged = []
    for row in legacy:
        cut = registry_from.get(row.employee_id)
        if cut is None:
            merged.append(row)
            continue
        if _utc(row.valid_from) >= cut:
            continue
        if row.valid_to is not None and _utc(row.valid_to) <= cut:
            merged.append(row)
            continue
        merged.append(SimpleNamespace(
            id=row.id, employee_id=row.employee_id, restaurant_id=row.restaurant_id,
            restaurant_role_id=row.restaurant_role_id, operational_area_id=row.operational_area_id,
            location_id=row.location_id, valid_from=row.valid_from, valid_to=cut,
            assignment_source=getattr(row, "assignment_source", None)))
    return merged + list(registry), registry_from
