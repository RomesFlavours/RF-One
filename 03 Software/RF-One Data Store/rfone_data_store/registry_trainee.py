"""Explicit POS correction on an existing card. Never a permission-bearing role."""
from sqlalchemy import select
from . import models as m, employee_directory as directory

TOKEN = 'TRAINEE'
ACTION = 'REGISTRY_TRAINEE'


def corrections(db, cards):
    """Only the exact open Training entry can authorize a correction."""
    from .hire_flow import HireFlowEntry as Entry, S_TRAINEE
    if not cards:
        return {}
    ev = m.EmployeeDirectoryEvent
    entries = dict(db.execute(select(Entry.id, Entry.employee_id).where(
        Entry.employee_id.in_(cards), Entry.status == S_TRAINEE)).all())
    if not entries:
        return {}
    result = {}
    for eid, details in db.execute(select(ev.employee_id, ev.details).where(
            ev.employee_id.in_(cards), ev.action == ACTION).order_by(ev.id)):
        if entries.get(details['entry_id']) == eid:
            result[eid, details['company_id']] = details
    return result


def correction(db, card, site):
    return corrections(db, [card]).get((card, site.company_id))


def prepare(db, card, rows, companies, actor):
    from . import hire_flow as hf, clover_role_sync as sync
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ValueError('Invalid role assignments.')
    selected = [int(r['company_id']) for r in rows if r['role_id'] == TOKEN]
    if not card:
        if selected:
            raise ValueError('Choose an existing employee card first.')
        return rows, {}
    employee = db.get(m.Employee, card, with_for_update=True, populate_existing=True)
    if not employee or employee.active is False:
        raise ValueError('Choose an active card.')
    prior = corrections(db, [card])
    company_ids = set(map(int, companies))
    normal = [r for r in rows if r['role_id'] != TOKEN]
    regular = {int(r['company_id']) for r in normal}
    for _, cid in prior:
        if cid not in selected:
            raise ValueError('Use Confirm hire in Training to replace Trainee with the planned role.')
    if len(set(selected)) != len(selected) or regular.intersection(selected):
        raise ValueError('Trainee must be the only role at this site. Check the other roles before saving.')
    pending = {}
    for cid in selected:
        if cid not in company_ids:
            raise ValueError('Select the site for Trainee.')
        matches = [s for s in hf.sites(db) if s.company_id == cid and s.merchant_id]
        if len(matches) != 1:
            raise ValueError('Check the Clover merchant for this site.')
        site = matches[0]
        links = sync.site_links(db, card, site.location_id)
        if len(links) != 1 or links[0].merchant_id != site.merchant_id or links[0].state != 'PRESENT':
            raise ValueError('Verify the existing Clover employee at this site before choosing Trainee.')
        link = links[0]
        if (card, cid) in prior:
            if prior[card, cid]['link_id'] != link.id:
                raise ValueError('The Clover link changed. Verify the identity first.')
            continue
        entries = list(db.scalars(select(hf.HireFlowEntry).where(
            hf.HireFlowEntry.employee_id == card, hf.HireFlowEntry.restaurant_id == site.restaurant_id,
            hf.HireFlowEntry.status.in_([hf.S_IDENTITY, hf.S_TRAINEE])).with_for_update()))
        if len(entries) > 1 or (entries and (entries[0].status != hf.S_TRAINEE or
                entries[0].clover_employee_id not in (None, '', link.external_employee_id))):
            raise ValueError('Check the Training and Clover identities for this site.')
        if not entries:
            from .training import continuous
            account, student = continuous.linked_identities(db, card)
            if not student or student.role != 'student' or not account or account.status != 'ACTIVE':
                raise ValueError('Open Training for this person at this site first. Choose the planned role there, then return here to correct Clover.')
            planned = next(r.get('planned_role_id') for r in rows if int(r['company_id']) == cid)
            if not planned or not str(planned).isdigit() or not hf.role_area(db, cid, int(planned)):
                raise ValueError('Select the planned role for Confirm hire at this site.')
            previous = hf.entry_for_card(db, card)
            if previous and previous.status == hf.S_EMPLOYEE and previous.restaurant_id == site.restaurant_id:
                raise ValueError('Hire already confirmed at this site. Review the employment record in Training.')
            entries = [hf.start_for_student(db, account_id=account.id, restaurant_id=site.restaurant_id,
                        planned_role_id=int(planned), actor_id=actor)]
        pending[cid] = (link, entries[0])
    return normal, pending


def record(db, card, pending, actor):
    for cid, (link, entry) in pending.items():
        entry.clover_employee_id = link.external_employee_id
        directory._event(db, ACTION, employee_id=card, link=link, account_id=actor,
                         details=dict(company_id=cid, entry_id=entry.id, link_id=link.id,
                                      clover_id=link.external_employee_id))
    db.flush()


def matches(db, card, site, links, employee_id):
    item = correction(db, card, site)
    return not item or (len(links) == 1 and links[0].id == item['link_id']
        and links[0].merchant_id == site.merchant_id and links[0].state == 'PRESENT'
        and links[0].external_employee_id == employee_id == item['clover_id'])
