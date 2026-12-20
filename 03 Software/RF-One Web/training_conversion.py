"""Prepare and validate a single Training to Registry conversion in the caller's transaction."""
from sqlalchemy import select, or_
from rfone_data_store import employee_directory as directory, hire_flow as hf, models as m
from rfone_data_store import people_registry as people, student_registry
from rfone_data_store.training import workspace as ws, enrollment
from training_card_checks import check_card_owner, evidence


def conversion_state(db, student, account, person_id, *, lock):
    if lock:
        # Registry also locks the employee before its linked accounts.
        initial = hf.card_for_account(db, account.id)
        if initial:
            db.get(m.Employee, initial, with_for_update=True)
        db.get(m.RFOneAccount, account.id, with_for_update=True, populate_existing=True)
        db.get(m.TrainingAccount, student.id, with_for_update=True, populate_existing=True)
    profile = db.get(ws.TrainingStudentProfile, student.id, with_for_update=lock)
    link = db.get(student_registry.TrainingPersonLink, student.id)
    if (account.status != 'ACTIVE' or student.role != 'student' or (profile and profile.archived_at)
            or (link and link.person_id != person_id) or ws.linked_account(db, student.id) != account):
        raise ValueError('Review the active student and Registry identity before converting.')
    person = db.get(m.CandidatePerson, person_id, with_for_update=lock)
    if not person or people.person_for_account(db, account.id) != person:
        raise ValueError('Review the Registry person first.')
    card_id = hf.card_for_account(db, account.id)
    if lock and card_id != initial:
        raise ValueError('The linked card changed. Reopen the conversion.')
    other = set(db.scalars(select(people.PersonEmployeeLink.employee_id).where(
        people.PersonEmployeeLink.person_id == person_id)))
    other.update([hf.card_for_person(db, person_id), profile.employee_id if profile else None,
                  directory.context_person_id(db, 'TRAINING', student.id)])
    if other - {None, card_id}:
        raise ValueError('A different Registry card is already linked. Review the identity first.')
    if card_id:
        if lock:
            check_card_owner(db, card_id, account, student)
        card = db.get(m.Employee, card_id)
        if not card or card.active is False:
            raise ValueError('Review the inactive Registry card before converting.')
    entry = hf.entry_for_card(db, card_id)
    if entry and lock:
        db.refresh(entry, with_for_update=True)
    if entry and entry.status == hf.S_TRAINEE and entry.person_id not in (None, person_id):
        raise ValueError('The open hire record belongs to a different person.')
    invitations = select(enrollment.EnrollmentInvitation.id).where(
        enrollment.EnrollmentInvitation.account_id == account.id)
    pending = db.scalars(select(hf.HireFlowEntry).where(
        or_(hf.HireFlowEntry.person_id == person_id, hf.HireFlowEntry.invitation_id.in_(invitations)),
        hf.HireFlowEntry.status.in_([hf.S_IDENTITY, hf.S_TRAINEE]))).all()
    if any(row != entry or row.status == hf.S_IDENTITY for row in pending):
        raise ValueError('Finish the existing hire record in Steps before converting this student.')
    if entry and entry.status == hf.S_IDENTITY:
        raise ValueError('Finish reviewing the identity in Steps before converting.')
    if entry and entry.status == hf.S_EMPLOYEE:
        raise ValueError('Already converted. Review the existing hire record.')
    if entry and entry.status != hf.S_TRAINEE:
        entry = None
    if not entry and 'EMPLOYEE' in people.company_statuses(db, person_id):
        raise ValueError('Already an employee in the Registry.')
    name = (person.full_name or account.display_name or '').strip()
    email = account.email or person.primary_email
    phone = (profile and profile.phone) or person.primary_phone
    match = False
    if not card_id:
        keys = evidence(name, email, phone) | evidence(account.display_name, person.primary_email, person.primary_phone)
        if lock:
            people.lock_identity_evidence(db, *keys)
        # Include dismissed cards. Reinstatement must be an explicit Registry decision.
        match = any(keys & evidence(*row) for row in db.execute(
            select(m.Employee.display_name, m.Employee.email, m.Employee.phone)))
    return dict(card_id=card_id, card_name=card.display_name if card_id else None, entry=entry, match=match, name=name, email=email, phone=phone)


def prepare_entry(db, state, account, actor, form):
    card_id, entry = state['card_id'], state['entry']
    expected = f"entry:{entry.id}" if entry else f"card:{card_id}" if card_id else "new"
    if form.get('conversion') != expected:
        raise ValueError('Review the current Registry card and hire details in Convert to Employee.')
    if entry:
        return entry
    if state['match']:
        raise ValueError('Check matching Registry cards before creating another one.')
    values = [form.get(k, '') for k in ('restaurant_id', 'planned_role_id')]
    if not all(v.isascii() and v.isdigit() and len(v) <= 9 for v in values):
        raise ValueError('Choose a site and a planned role.')
    site_id, role_id = map(int, values)
    hf._site_and_role(db, site_id, role_id)
    if not card_id:
        if form.get('create_card') != 'yes' or not state['name']:
            raise ValueError('Confirm the new Registry card before converting.')
        card = directory.create_person(db, display_name=state['name'], email=state['email'],
                                       phone=state['phone'], account_id=actor.id)
        hf.link_account_to_card(db, account_id=account.id, employee_id=card.id, actor_id=actor.id)
    return hf.start_for_student(db, account_id=account.id, restaurant_id=site_id,
                                planned_role_id=role_id, actor_id=actor.id)
