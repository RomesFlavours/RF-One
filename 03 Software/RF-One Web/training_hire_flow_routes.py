"""Training pages of the hire flow (HIRE_FLOW_001, Product Owner 2026-12-03).

* Entry page (/training/manage/entries/<id>): the person sent to Training from Selection, with the site,
  the planned role and one outcome per step (card, invitation, Clover at entry, hire, Clover at hire).
  Each incomplete step is resumed alone from here.
* Registry card page (/training/manage/students/<id>/registry-card): bind a Training account to an existing
  Registry card (for example someone who already works at Winter Park and Mount Dora), keeping the card's
  sites, roles and Clover employee IDs. The person in charge always chooses the card.

Local installations show Italian (RFONE_UI_LANGUAGE=it), shared ones English.
"""
import os

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from rfone_data_store import models as m, hire_flow as hf, people_registry as people
from rfone_data_store import rfone_web_session as shared
from rfone_data_store.training import workspace as ws
import training_auto_invite as auto


def tr(en, it):
    return it if os.environ.get('RFONE_UI_LANGUAGE') == 'it' else en


STEP_LABELS = {
    hf.PENDING: ('To do', 'Da fare'), hf.WORKING: ('In progress', 'In corso'), hf.DONE: ('Done', 'Fatto'),
    hf.FAILED: ('Failed', 'Non riuscito'), hf.BLOCKED: ('Blocked', 'Bloccato'), hf.UNCERTAIN: ('To verify', 'Da verificare'),
}


def step_label(state):
    en, it = STEP_LABELS.get(state, (state, state))
    return tr(en, it)


def may_choose_identity(db, account):
    """Choosing which card a person is changes a Registry identity: administrators, the owner or
    Registry (EMPLOYEES) administrators only, in addition to being a Training trainer."""
    return bool(account and (account.is_admin or account.is_owner
                             or shared.account_is_domain_admin(db, account, 'EMPLOYEES')))


def entry_view(db, entry):
    the_site = hf.site(db, entry.restaurant_id)
    role = db.get(m.RestaurantRole, entry.planned_role_id)
    from rfone_data_store.training import enrollment as enroll
    invitation = db.get(enroll.EnrollmentInvitation, entry.invitation_id) if entry.invitation_id else None
    return dict(entry=entry, site=the_site, role=role, card=hf.card_summary(db, entry.employee_id) if entry.employee_id else None,
                invitation=invitation, activated=bool(invitation and invitation.consumed_at),
                candidates=hf.identity_candidates(db, entry) if entry.status == hf.S_IDENTITY else [])


def install(app, *, SessionFactory, auth, trainer):
    app.jinja_env.globals.update(hf_t=tr, hf_step=step_label)

    def current(db):
        return auth.load_current_account(db)

    @app.route('/training/manage/entries/<int:entry_id>', methods=['GET', 'POST'])
    @trainer
    def tw_hire_entry(entry_id):
        if request.method == 'POST':
            auth.require_csrf()
            action = request.form.get('action')
            with SessionFactory() as db:
                actor = current(db)
                entry = db.get(hf.HireFlowEntry, entry_id) or abort(404)
                actor_id = actor.id
                if action == 'choose_card':
                    if not may_choose_identity(db, actor):
                        abort(403)
                    try:
                        hf.choose_card(db, entry, request.form.get('choice', ''), actor_id)
                        db.commit()
                    except ValueError as exc:
                        db.rollback(); flash(str(exc), 'error')
                        return redirect(url_for('tw_hire_entry', entry_id=entry_id))
            if action == 'choose_card':
                auto.continue_entry(SessionFactory, entry_id, actor_id=actor_id)
                flash(tr('Card chosen. The invitation and Clover steps ran: see their outcome below.',
                         'Scheda scelta. Invito e Clover sono stati eseguiti: vedi gli esiti qui sotto.'), 'info')
            elif action == 'invite':
                with SessionFactory() as db:
                    hirer_id = db.get(hf.HireFlowEntry, entry_id).created_by_id
                state, message = auto.run_invitation(SessionFactory, entry_id, hirer_id=hirer_id)
                flash(message or step_label(state), 'info' if state == hf.DONE else 'error')
            elif action == 'clover_entry':
                state, message = auto.run_clover_entry(SessionFactory, entry_id, actor_id=actor_id)
                flash(message or step_label(state), 'info' if state == hf.DONE else 'error')
            elif action == 'clover_hire':
                state, message = run_clover_hire(SessionFactory, entry_id, actor_id=actor_id)
                flash(message or step_label(state), 'info' if state == hf.DONE else 'error')
            elif action != 'choose_card':
                abort(400)
            return redirect(url_for('tw_hire_entry', entry_id=entry_id))
        with SessionFactory() as db:
            entry = db.get(hf.HireFlowEntry, entry_id) or abort(404)
            return render_template('training_workspace/hire_entry.html', active_tab='students',
                                   help_section='training_hire_entry', may_choose=may_choose_identity(db, current(db)),
                                   **entry_view(db, entry))

    @app.route('/training/manage/students/<int:student_id>/registry-card', methods=['GET', 'POST'])
    @trainer
    def tw_student_card(student_id):
        with SessionFactory() as db:
            actor = current(db)
            if not may_choose_identity(db, actor):
                abort(403)
            training = db.get(m.TrainingAccount, student_id)
            account = ws.linked_account(db, student_id) if training and training.role == 'student' else None
            if account is None:
                abort(404)
            linked = hf.card_for_account(db, account.id)
            person = people.person_for_account(db, account.id)
            name = (person.full_name if person and person.full_name else account.display_name) or ''
            email = (person.primary_email if person else None) or account.email or ''
            phone = (person.primary_phone if person else None) or ws.profile(db, student_id).phone or ''
            candidates = hf.card_candidates(db, name=name, email=email, phone=phone)
            if request.method == 'POST':
                auth.require_csrf()
                choice = request.form.get('choice', '')
                allowed = {f"card:{c['id']}" for c in candidates}
                try:
                    if linked is not None:
                        raise ValueError(tr('This account is already linked to a card.', 'Questo account è già collegato a una scheda.'))
                    if choice not in allowed:
                        raise ValueError(tr('The list of cards changed or no card was chosen. Choose again.',
                                            "L'elenco delle schede è cambiato o non hai scelto una scheda. Scegli di nuovo."))
                    from training_card_checks import check_card_owner
                    card_id = int(choice.split(':', 1)[1])
                    check_card_owner(db, card_id, account, training)
                    if account.status != 'ACTIVE' or ws.profile(db, student_id).archived_at:
                        raise ValueError('Restore the student before linking a Registry card.')
                    if person and hf.card_for_person(db, person.id) not in (None, card_id):
                        raise ValueError('This person is already linked to another Registry card.')
                    if not any(c['id'] == card_id for c in hf.card_candidates(db, name=name, email=email, phone=phone)):
                        raise ValueError('The card changed. Review the match again.')
                    hf.link_account_to_card(db, account_id=account.id, employee_id=card_id, actor_id=actor.id)
                    db.commit()
                except ValueError as exc:
                    db.rollback(); flash(str(exc), 'error')
                    return redirect(url_for('tw_student_card', student_id=student_id))
                flash(tr('Account linked to the Registry card. Sites, roles and Clover employee IDs are unchanged.',
                         "Account collegato alla scheda anagrafica. Sedi, ruoli e Clover employee ID sono invariati."), 'info')
                return redirect(url_for('tw_students') + f'#student-{student_id}')
            return render_template('training_workspace/student_card.html', active_tab='students',
                                   help_section='training_student_card', student=training, account=account,
                                   name=name, email=email, phone=phone, candidates=candidates,
                                   linked=hf.card_summary(db, linked) if linked else None,
                                   preselected=hf.evident_card(candidates))


def hire_choices(db):
    """Sites and active roles for a hire record (site + planned role)."""
    roles = list(db.scalars(select(m.RestaurantRole).where(m.RestaurantRole.active.isnot(False)).order_by(m.RestaurantRole.name)))
    return [s for s in hf.sites(db) if s.company_id], roles


def install_student_hire_record(app, *, SessionFactory, auth, trainer):
    @app.route('/training/manage/students/<int:student_id>/hire-record', methods=['GET', 'POST'])
    @trainer
    def tw_student_hire_record(student_id):
        """Pino, 14 Dec 2026: a student without a hire record (invited directly, or entered in the Registry by
        hand) gets one, so Confirm hire closes the Training position instead of Archive."""
        with SessionFactory() as db:
            actor = auth.load_current_account(db)
            if not may_choose_identity(db, actor):
                abort(403)
            training = db.get(m.TrainingAccount, student_id)
            account = ws.linked_account(db, student_id) if training and training.role == 'student' else None
            if account is None:
                abort(404)
            card = hf.card_for_account(db, account.id)
            if request.method == 'POST':
                auth.require_csrf()
                try:
                    raw_site, raw_role = request.form.get('restaurant_id', ''), request.form.get('planned_role_id', '')
                    if not raw_site.isdecimal() or not raw_role.isdecimal():
                        raise ValueError(tr('Choose the site and the planned role.', 'Scegli la sede e il ruolo previsto.'))
                    entry = hf.start_for_student(db, account_id=account.id, restaurant_id=int(raw_site),
                                                 planned_role_id=int(raw_role), actor_id=actor.id)
                    db.commit()
                except ValueError as exc:
                    db.rollback(); flash(str(exc), 'error')
                    return redirect(url_for('tw_student_hire_record', student_id=student_id))
                flash(tr('Hire record opened: Trainee in the Registry at the site. Confirm hire closes it with the planned role.',
                         "Scheda di assunzione aperta: Trainee in Anagrafica nella sede. Conferma assunzione la chiude con il ruolo previsto."), 'info')
                return redirect(url_for('tw_hire_entry', entry_id=entry.id))
            sites, roles = hire_choices(db)
            return render_template('training_workspace/student_hire_record.html', active_tab='students',
                                   help_section='training_student_card', student=training, account=account,
                                   card=hf.card_summary(db, card) if card else None, sites=sites, roles=roles)


def run_clover_hire(SessionFactory, entry_id, *, actor_id):
    with SessionFactory() as db:
        entry = db.get(hf.HireFlowEntry, entry_id)
        try:
            state = hf.clover_hire(db, entry, actor_id=actor_id)
        except ValueError as exc:
            db.rollback()
            return hf.FAILED, str(exc)
        message = entry.clover_hire_message
        db.commit()
    return state, message
