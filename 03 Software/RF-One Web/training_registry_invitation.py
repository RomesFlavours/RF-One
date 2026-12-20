"""Registry-origin Training invitations. The card comes from Registry and cannot be switched."""
from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from rfone_data_store import access_profiles as profiles, employee_directory as directory
from rfone_data_store import hire_flow as hf, models as m, people_registry as people
from rfone_data_store import rfone_account_service as accounts, student_registry as registry
from rfone_data_store.training import continuous, workspace as ws
import training_integration as integration
from training_account_routes import invite
from training_card_checks import check_training_recipient
from training_hire_flow_routes import may_choose_identity


def review(db, card, email, phone, *, lock):
    """Return only a safe, explicit choice. Do not infer a link from an identical name."""
    if card.active is False:
        raise ValueError('This person is dismissed in Registry. Restore the card before sending an invitation.')
    if lock:
        list(db.scalars(select(m.RFOneAccount).join(m.EmployeeContextLink,
            m.EmployeeContextLink.rfone_account_id == m.RFOneAccount.id).where(
            m.EmployeeContextLink.employee_id == card.id).with_for_update().execution_options(populate_existing=True)))
    existing, learner = continuous.linked_identities(db, card.id)
    placeholder = hf.placeholder_login(db, card.id)
    if learner:
        raise ValueError('This person already has a Training account. Use Assign Courses in Registry.')
    if existing and existing != placeholder:
        raise ValueError('This card already has an RF-One login. Use Assign Courses in Registry for this login.')
    if profiles.has_additional_role_access(db, card.id):
        raise ValueError('Review the permissions for this role in Registry before enabling Training.')
    name = (card.display_name or '').strip()
    if not name:
        raise ValueError('Add the employee name in Registry first.')
    if lock:
        people.lock_identity_evidence(db, name, email, phone)
    check_training_recipient(db, card, existing, learner, extra=(name, email, phone))
    if not email:
        if lock:
            raise ValueError('Enter the invitation email.')
        return None, None, placeholder
    matches = [r for r in registry.candidates(db, name, email, '')
               if not placeholder or r['key'] != f'account:{placeholder.id}']
    if not matches:
        return None, None, placeholder
    if len(matches) > 1:
        raise ValueError('Several records match this name or email. Check the email and linked logins in Registry before inviting.')
    match = matches[0]
    kind, value = match['key'].split(':')
    person = db.get(m.CandidatePerson, int(value), with_for_update=lock) if kind == 'person' else None
    if person:
        linked = hf.card_for_person(db, person.id)
        cards = set(db.scalars(select(people.PersonEmployeeLink.employee_id).where(
            people.PersonEmployeeLink.person_id == person.id)))
        if linked not in (None, card.id) or cards - {card.id}:
            raise ValueError('This person belongs to another Registry card. Review both cards in Registry before inviting.')
        if db.scalar(select(registry.TrainingPersonLink.training_account_id).where(
                registry.TrainingPersonLink.person_id == person.id)):
            raise ValueError('This person is already in Training. Check Students and Archive before linking the card.')
        account_id = db.scalar(select(people.PersonAccountLink.account_id).where(
            people.PersonAccountLink.person_id == person.id))
    elif kind == 'account':
        account_id = int(value)
    else:
        raise ValueError('The person changed. Reload this page.')
    if not account_id:
        if person.primary_email and person.primary_email.casefold() != email.casefold():
            raise ValueError('A Selection record has the same name but a different email. Verify the contact before linking.')
        if hf._name_key(person.full_name) != hf._name_key(name):
            raise ValueError('This email matches a different name in Selection. Check the contact in Registry.')
        return match, None, placeholder
    login = db.get(m.RFOneAccount, account_id, with_for_update=lock, populate_existing=True)
    if not login:
        raise ValueError('The login changed. Reload this page.')
    other = hf.card_for_account(db, login.id)
    if other is not None:
        old = db.get(m.Employee, other, with_for_update=lock, populate_existing=True)
        if old and old.active is False:
            # A dismissed duplicate can have an automatically generated stub with no credentials.
            # Leave both cards in place. Only the active card's own stub may become a student.
            if (placeholder and kind == 'account' and integration.dismissed_invitation_stub(db, old) == login
                    and (old.email or '').strip().casefold() == email.casefold()
                    and (card.email or '').strip().casefold() == email.casefold()
                    and hf._name_key(old.display_name) == hf._name_key(name)
                    and not continuous.linked_identities(db, other)[1]):
                return dict(match, key=f'dismissed:{other}:{login.id}', dismissed=other,
                            unused_id=login.id), None, placeholder
            raise ValueError(f'A matching login belongs to dismissed Registry card #{other}. Ask a Registry administrator to check the login on #{other} before inviting from #{card.id}.')
        raise ValueError(f'A matching login belongs to Registry card #{other}. Check that card before inviting.')
    if not login.email or login.email.strip().casefold() != email.casefold():
        raise ValueError('The name matches an RF-One login with a different email. Check the email in Registry or ask an administrator to review the login.')
    if (not card.email or card.email.strip().casefold() != email.casefold()
            or hf._name_key(login.display_name) != hf._name_key(name)):
        raise ValueError('The login and Registry card must have the same name and email. Verify the contact in Registry first.')
    if login.status != 'ACTIVE' or login.is_admin or login.is_owner:
        raise ValueError('This email belongs to a disabled or privileged login. Ask an administrator to review its access.')
    if integration.get_link_for_rfone_account(db, login.id):
        raise ValueError('This login already has Training access. Find the student in Students or Archive.')
    if (profiles.has_additional_role_access(db, card.id, login.id)
            or db.scalar(select(profiles.CompanyMembership.id).where(
                profiles.CompanyMembership.account_id == login.id, profiles.CompanyMembership.valid_to.is_(None)))
            or accounts.list_domain_access_for_account(db, login.id)
            or db.scalar(select(m.RFOneAccountDomainAccess.id).where(
                m.RFOneAccountDomainAccess.account_id == login.id))
            or db.scalar(select(m.RFOneAccountDomainItemAccess.account_id).where(
                m.RFOneAccountDomainItemAccess.account_id == login.id))):
        raise ValueError('This login has existing permissions or assignments. Ask an administrator to verify them before linking.')
    return match, login, placeholder


def registry_invitation(factory, auth, card_id):
    post = request.method == 'POST'
    if post:
        auth.require_csrf()
    with factory() as db:
        actor = auth.load_current_account(db)
        if not may_choose_identity(db, actor):
            abort(403)
        card = db.get(m.Employee, card_id, with_for_update=post)
        if not card or directory.resolve_employee_id(db, card_id) != card_id:
            abort(404)
        email = (card.email or request.form.get('email') or '').strip().lower()
        phone = (card.phone or '').strip()
        match = login = error = None
        blocked = False
        summary = hf.card_summary(db, card_id)
        try:
            match, login, placeholder = review(db, card, email, phone, lock=post)
        except ValueError as exc:
            error, blocked = str(exc), True
        if post and not blocked:
            try:
                if request.form.get('card') != f'card:{card_id}' or request.form.get('action') != 'invite_card':
                    raise ValueError('Review the employee below before sending the invitation.')
                if request.form.get('original_email') != (card.email or '') or request.form.get('original_name') != card.display_name:
                    raise ValueError('The Registry contact changed. Check the updated details before sending.')
                confirmation = request.form.get('confirmation') or None
                if confirmation != (match['key'] if match else None):
                    raise ValueError('Check the matching record below before sending the invitation.')
                first, last = card.display_name.split()[0], card.display_name.split()[-1]
                username = integration.generate_username(db, first, last)
                password = integration.generate_initial_password() if not login else None
                account, student = integration.create_student_via_rf_one(db, username=username,
                    display_name=card.display_name, password=password, email=email, confirmation=confirmation,
                    placeholder=None if login else placeholder,
                    **({'reviewed_stub_id': match['unused_id']} if match and 'unused_id' in match else {}))
                if (login and account.id != login.id) or (not login and account.username != username.lower()):
                    raise ValueError('The login changed. Reload and check the employee again.')
                if login and placeholder:
                    # Only detach the never-used stub. Preserve both records and the audit trail.
                    if hf.placeholder_login(db, card_id) != placeholder:
                        raise ValueError('The Registry login changed. Review this card again.')
                    stub = db.scalar(select(m.EmployeeContextLink.id).where(
                        m.EmployeeContextLink.employee_id == card_id,
                        m.EmployeeContextLink.rfone_account_id == placeholder.id))
                    directory.unlink_context(db, employee_id=card_id, link_id=stub, account_id=actor.id)
                hf.link_account_to_card(db, account_id=account.id, employee_id=card_id, actor_id=actor.id)
                ws.profile(db, student.id).phone = phone
                db.commit()
            except (ValueError, IntegrityError) as exc:
                db.rollback()
                error = str(exc) if isinstance(exc, ValueError) else 'The record changed. Reload and review the card.'
            else:
                try:
                    sent = invite(db, account, initial_password=password, display_username=None if login else username)
                except Exception:
                    db.rollback()
                    from flask import current_app
                    current_app.logger.exception('Training delivery failed for Registry card %s', card_id)
                    sent = False
                flash('Training invitation sent.' if sent else 'Student saved. Use Resend invitation in Students.',
                      'info' if sent else 'error')
                return redirect(url_for('tw_students', q=account.username))
        return render_template('training_workspace/registry_invitation.html', active_tab='students',
            help_section='training_students', card=summary, email=email, match=match, login=login,
            problem=error, blocked=blocked), 400 if post else 200
