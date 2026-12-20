"""Identity checks shared by Registry and Training. Matches prompt review, never auto-link."""
from rfone_data_store import hire_flow as hf, models as m, people_registry as people
from rfone_data_store.training import continuous, workspace as ws


def evidence(name, email, phone):
    return {key for key in (hf._name_key(name), (email or '').strip().casefold(),
                            hf._phone_key(phone)) if key}


def check_training_recipient(db, card, account, student, *, extra=()):
    """Do not provision a second learner when a contact or name already exists."""
    if student:
        return
    keys = evidence(card.display_name, card.email, card.phone)
    if account:
        keys.update(evidence(account.display_name, account.email, None))
    if extra:
        keys.update(evidence(*extra))
    people.lock_identity_evidence(db, *keys)
    for row in ws.roster(db):
        if keys & evidence(row['name'], row['email'], row['phone']):
            raise ValueError('Possible existing student. In Training > Students check active and archived '
                             'students, then use Link to Registry card after verifying identity. Nothing created.')


def check_card_owner(db, card_id, account, student):
    """Validate all explicit bridges, including older indirect links and dormant logins."""
    card = db.get(m.Employee, card_id, with_for_update=True, populate_existing=True)
    if not card or card.active is False:
        raise ValueError('Registry card unavailable.')
    login, learner = continuous.linked_identities(db, card_id)
    if ((learner and learner.id != student.id) or
            (login and login.id != account.id and not hf.placeholder_login(db, card_id))):
        raise ValueError('This card belongs to another login or student. Review Registry links first.')
    return card
