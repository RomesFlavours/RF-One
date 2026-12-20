"""Employee training through the existing catalog, needs, assignments and student history."""
from sqlalchemy import select

from .. import access_profiles, employee_directory as directory, models as m, people_registry as people
from ..student_registry import TrainingPersonLink
from . import service, workspace as ws


class ArchivedStudent(ValueError):
    """A linked student must be restored explicitly in Training."""


def linked_identities(db, employee_id):
    """Explicit card bridges only. Never select an identity by email or name."""
    links = list(db.scalars(select(m.EmployeeContextLink).where(
        m.EmployeeContextLink.employee_id == employee_id)))
    accounts = {x.rfone_account_id for x in links if x.rfone_account_id}
    students = {x.training_account_id for x in links if x.training_account_id}
    persons = {x.candidate_person_id for x in links if x.candidate_person_id}
    persons.update(db.scalars(select(people.PersonEmployeeLink.person_id).where(
        people.PersonEmployeeLink.employee_id == employee_id)))
    students.update(db.scalars(select(m.TrainingAccount.id).where(
        m.TrainingAccount.acting_identity_id.in_([x.acting_identity_id for x in links if x.acting_identity_id]))))
    students.update(db.scalars(select(ws.TrainingStudentProfile.training_account_id).where(
        ws.TrainingStudentProfile.employee_id == employee_id)))
    # The first known edge can be on any side of the login/person/student triangle.
    bridges = [
        (accounts, people.PersonAccountLink.account_id, persons, people.PersonAccountLink.person_id),
        (students, TrainingPersonLink.training_account_id, persons, TrainingPersonLink.person_id),
        (accounts, m.RFOneTrainingIdentityLink.rfone_account_id,
         students, m.RFOneTrainingIdentityLink.training_account_id),
    ]
    def size():
        return len(accounts) + len(students) + len(persons)

    previous = 0
    while previous != size():
        previous = size()
        for left, source, right, target in bridges:
            for a, b in db.execute(select(source, target).where(source.in_(left) | target.in_(right))):
                left.add(a)
                right.add(b)
    if db.scalar(select(people.PersonEmployeeLink.employee_id).where(
            people.PersonEmployeeLink.person_id.in_(persons),
            people.PersonEmployeeLink.employee_id != employee_id)):
        raise ValueError('This person is also linked to another employee.')
    if len(accounts) > 1:
        # HIRE_FLOW can link a real login alongside an inert Registry placeholder.
        logins = db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.id.in_(accounts)).with_for_update())
        real = {a.id for a in logins if not access_profiles.unused_employee_login(db, a)}
        if real:
            accounts = real
    if any(len(ids) > 1 for ids in (accounts, students, persons)):
        raise ValueError('Resolve conflicting Registry or Training links first.')
    for kind, ids in [('RFONE_ACCOUNT', accounts), ('TRAINING', students), ('CANDIDATE', persons)]:
        for key in ids:
            if directory.context_person_id(db, kind, key) not in (None, employee_id):
                raise ValueError('Identity already linked to another employee.')
    account = db.get(m.RFOneAccount, next(iter(accounts)), with_for_update=True) if accounts else None
    student = db.get(m.TrainingAccount, next(iter(students)), with_for_update=True) if students else None
    if student:
        profile = db.get(ws.TrainingStudentProfile, student.id)
        if profile and profile.archived_at and profile.employee_id in (None, employee_id):
            inactive = ' The linked RF-One login is inactive.' if account and account.status == 'INACTIVE' else ''
            raise ArchivedStudent('This student is archived in Training.' + inactive +
                                  ' Review the archived student and restore it before continuing.')
        if student.role not in ('student', 'trainer') or (profile and (
                profile.archived_at or profile.employee_id not in (None, employee_id))):
            raise ValueError('Training identity unavailable. Review its role, status and links.')
    return account, student


def assign(db, student, trainer_id, selected):
    """The locked student serializes repeat submissions across trainers and needs."""
    catalog = {p.id: p.title for p in service.list_all_pills(db)}
    if not selected or not selected <= catalog.keys():
        raise ValueError('Choose one or more available courses.')
    existing = {a.pill_id for a in service.student_assignments(db, student.id)}
    missing = sorted(selected - existing)
    if not missing:
        raise ValueError('All selected courses are already assigned. History was kept.')
    need = service.create_need(db, student_account_id=student.id, text='Continuous training',
                               origin='other', created_by_account_id=trainer_id)
    for key in missing:
        service.assign_pill(db, need_id=need.id, pill_id=key, assigned_by_account_id=trainer_id)
    return {key: catalog[key] for key in missing}
