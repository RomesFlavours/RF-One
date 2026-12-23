"""Historical labels only. No assignment, credential or Clover writes."""
from collections import defaultdict
from datetime import datetime, timezone
from sqlalchemy import select, delete
from . import access_profiles as p, employee_directory as directory, models as m


def _utc(t):
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def last_roles(db, days):
    """Most recent interval per company, keeping concurrent roles together."""
    result = defaultdict(list)
    if not days:
        return result
    member, role = p.CompanyMembership, p.RoleProfileAssignment
    latest = {}
    for mem, grant, company, name in db.execute(select(member, role, p.CompanyContext, m.RestaurantRole.name)
            .select_from(member).join(p.CompanyContext, p.CompanyContext.id == member.company_id)
            .join(role, role.membership_id == member.id)
            .join(m.RestaurantRole, m.RestaurantRole.id == role.role_id)
            .where(member.employee_id.in_(days))):
        eid = mem.employee_id
        start = max(_utc(mem.valid_from), _utc(grant.valid_from))
        end = min((_utc(t) for t in (mem.valid_to, grant.valid_to) if t), default=None)
        day = days[eid]
        if (day and p.local_day(start).isoformat() > day) or (end and end <= start):
            continue
        rank = end if end and (not day or p.local_day(end).isoformat() <= day) else datetime.max.replace(tzinfo=timezone.utc)
        key = (eid, company.id, company.name)
        if key not in latest or rank > latest[key][0]:
            latest[key] = rank, set()
        if rank == latest[key][0]:
            latest[key][1].add(name)
    locations = dict(db.execute(select(m.RestaurantLocation.location_id, p.CompanyContext.id)
        .select_from(m.RestaurantLocation).join(m.Restaurant, m.Restaurant.id == m.RestaurantLocation.restaurant_id)
        .join(p.CompanyContext, p.CompanyContext.legal_entity_id == m.Restaurant.legal_entity_id)
        .where(m.RestaurantLocation.valid_to.is_(None))).all())
    for (eid, _, company), (_, names) in sorted(latest.items()):
        result[eid].append(f"{company} · {', '.join(sorted(names))}")
    groups = defaultdict(list)
    for link, site in db.execute(select(m.EmployeeCloverLink, m.Location.name)
            .join(m.Location, m.Location.id == m.EmployeeCloverLink.location_id)
            .where(m.EmployeeCloverLink.employee_id.in_(days)).order_by(m.Location.name)):
        groups[link.employee_id, link.location_id, site].append(link)
    for (eid, loc, site), links in groups.items():
        if any(k[:2] == (eid, locations.get(loc)) for k in latest):
            continue
        if len(links) != 1 or links[0].state == 'UNVERIFIED':
            continue
        link = links[0]
        snap = link.snapshot or {}
        day = days[eid]
        observed = snap.get('roles_observed_at')
        names = directory.named_roles(snap)
        if day and observed and str(observed)[:10] > day:
            names = {}
        if not names:
            event = m.EmployeeDirectoryEvent
            for ev in db.scalars(select(event).where(event.employee_id == eid, event.link_id == link.id,
                    event.action.in_(['IMPORT','CLOVER_ROLE_OBSERVED','CLOVER_ROLE_CHANGE'])).order_by(event.id.desc())):
                if day and p.local_day(ev.created_at).isoformat() > day:
                    continue
                names = ev.details.get('after') or directory.named_roles(ev.details.get('snapshot'))
                if names:
                    break
        if names:
            result[eid].append(f"{site} (Clover) · {', '.join(sorted(set(names.values())))}")
    return result


def archive(db, employee_id, actor, day):
    # Caller holds the employee lock. Deletion must work even without a decryption key.
    roles = last_roles(db, {employee_id: day})[employee_id]
    removed = db.execute(delete(m.EmployeeBankingInformation).where(
        m.EmployeeBankingInformation.employee_id == employee_id)).rowcount
    directory._event(db, 'DISMISSAL_HISTORY', employee_id=employee_id, account_id=actor,
                     details={'date': day, 'last_roles': roles, 'banking_removed': bool(removed)})


def history(db, days):
    if not days:
        return {}
    ev = m.EmployeeDirectoryEvent
    saved = {}
    for eid, details in db.execute(select(ev.employee_id, ev.details).where(
            ev.employee_id.in_(days), ev.action == 'DISMISSAL_HISTORY').order_by(ev.id)):
        saved[eid] = details
    missing = {eid: day for eid, day in days.items() if not saved.get(eid, {}).get('last_roles')}
    roles = last_roles(db, missing)
    return {eid: saved.get(eid, {}).get('last_roles') or roles[eid] for eid in days}


def clover_emails(db, ids):
    """Only use unambiguous linked contact evidence, never as a payment address."""
    if not ids:
        return {}
    candidates = defaultdict(dict)
    seen, uncertain = set(), set()
    for link in db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id.in_(ids))):
        eid = link.employee_id
        identity = eid, link.location_id
        if identity in seen or link.state == 'UNVERIFIED':
            uncertain.add(eid)
        seen.add(identity)
        email = ((link.snapshot or {}).get('email') or '').strip()
        if email:
            candidates[eid][email.casefold()] = email
    return {eid: next(iter(values.values())) for eid, values in candidates.items()
            if len(values) == 1 and eid not in uncertain}
