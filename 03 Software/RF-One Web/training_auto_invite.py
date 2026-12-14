"""Send to Training: Selection hands the person to Training (HIRE_FLOW_001, Product Owner 2026-12-03).

Selection calls this server to server right after it saves the Send to Training decision, which it allows
only after an approved practical test and with the site and the planned role set on the position. The
request is signed with a key derived from the RFONE_FLASK_SECRET_KEY every RF-One app already shares.

What happens here, each step with its own outcome (returned to Selection and kept on the entry):

1. Card: the Registry card is reused (already bridged to the Selection person, or the only card with the
   same email or phone) or created when nobody matches. When several cards could be the person, or only a
   name matches, nothing is guessed: the person in charge chooses on Training -> Students.
   The card becomes Trainee at the position's site (company membership); the planned role is kept for the
   hire. Hired is recorded only at Confirm hire.
2. Invitation: one Training invitation per entry, issued by a Training trainer (the person who sent to
   Training if a trainer, otherwise the position's manager, the owner, an administrator, any trainer).
3. Clover: in the site's merchant the card's employee keeps its ID (or is created when the card has none and no
   unlinked Clover employee could be the same person) and gets its Registry roles for the site plus Trainee
   (`rfone_data_store.hire_flow.clover_entry`).

A repeated call never creates a second entry, card or invitation: it reports the current outcomes.
"""
import hashlib
import hmac
import json
import os
import time

from flask import jsonify, request, url_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from rfone_data_store import models as m, hire_flow as hf
from rfone_data_store.training import enrollment as enroll
from rfone_data_store.technical import account_email
import training_integration as integration
from training_account_routes import public_base

CONTEXT = b'rfone-training-auto-invite-v1'
MAX_SKEW_SECONDS = 300


def signing_key(secret):
    return hmac.new(secret.encode(), CONTEXT, hashlib.sha256).digest()


def sign(secret, body):
    return hmac.new(signing_key(secret), body, hashlib.sha256).hexdigest()


def _is_trainer(db, account):
    if not account or account.status != 'ACTIVE':
        return False
    result = integration.check_training_authorization(db, account)
    return bool(result.training_account and result.training_account.role == 'trainer')


def _issuer(db, hirer, selection_id):
    """The trainer the invitation is issued by, chosen in this order: the person who
    sent to Training, the position's manager, the RF-One owner, an RF-One administrator,
    then any active trainer. Every candidate is re-checked as a current Training trainer."""
    from rfone_data_store.selection import workspace_models as selection
    pc = db.get(selection.WorkspacePositionCandidate, selection_id) if selection_id else None
    position = db.get(selection.WorkspacePosition, pc.position_id) if pc else None
    first = [hirer]
    if position and position.manager_account_id:
        first.append(db.get(m.RFOneAccount, position.manager_account_id))
    return default_trainer(db, first)


def default_trainer(db, first=()):
    """The first current Training trainer among `first`, then the RF-One owner, an
    administrator, then any active trainer."""
    candidates = list(first)
    candidates += list(db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.is_owner.is_(True))))
    candidates += list(db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.is_admin.is_(True))
                                  .order_by(m.RFOneAccount.id)))
    candidates += list(db.scalars(select(m.RFOneAccount)
        .join(m.RFOneTrainingIdentityLink, m.RFOneTrainingIdentityLink.rfone_account_id == m.RFOneAccount.id)
        .join(m.TrainingAccount, m.TrainingAccount.id == m.RFOneTrainingIdentityLink.training_account_id)
        .where(m.TrainingAccount.role == 'trainer').order_by(m.RFOneAccount.id)))
    for account in candidates:
        if _is_trainer(db, account):
            return account
    return None


def entry_url(entry_id):
    return url_for('tw_hire_entry', entry_id=entry_id)


def outcomes(entry):
    """The three step outcomes of an entry, for Selection and for the entry page."""
    card = ('DONE' if entry.employee_id else 'CHOOSE')
    return dict(card=card, invitation=entry.invite_state, invitation_message=entry.invite_message,
                clover=entry.clover_entry_state, clover_message=entry.clover_entry_message,
                clover_roles=entry.clover_entry_roles or [])


def run_invitation(SessionFactory, entry_id, *, hirer_id):
    """Issue the entry's invitation and email it. Returns (state, message)."""
    with SessionFactory() as db:
        entry = db.get(hf.HireFlowEntry, entry_id)
        if not hf.invitation_needed(db, entry):
            return entry.invite_state, entry.invite_message
        hirer = db.get(m.RFOneAccount, hirer_id)
        issuer = _issuer(db, hirer, entry.selection_id)
        if not issuer:
            entry.invite_state = hf.FAILED
            entry.invite_message = hf._t('No Training trainer is set to send invitations.',
                                         'Nessun trainer del Training è impostato per inviare gli inviti.')
            db.commit()
            return entry.invite_state, entry.invite_message
        try:
            invitation, token = hf.issue_invitation(db, entry, issuer_id=issuer.id)
            email, name = invitation.email, invitation.name
            link = public_base() + url_for('tw_enrollment_link', token=token)
            db.commit()
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            entry = db.get(hf.HireFlowEntry, entry_id)
            entry.invite_state = hf.FAILED
            entry.invite_message = str(exc) if isinstance(exc, ValueError) else 'Another session updated this invitation.'
            db.commit()
            return entry.invite_state, entry.invite_message
    try:
        from training_enrollment_routes import invitation_email
        subject, body = invitation_email(name, link)
        account_email.send_email(to_address=email, subject=subject, text_body=body)
        sent, message = True, hf._t(f'Training invitation emailed to {email}.', f'Invito al Training inviato a {email}.')
    except account_email.EmailSendError:
        sent, message = False, hf._t('Invitation created but the email could not be sent. Resend it from the entry after one minute.',
                                     "Invito creato ma l'email non è partita. Rinvialo dalla pagina dell'ingresso dopo un minuto.")
    with SessionFactory() as db:
        entry = db.get(hf.HireFlowEntry, entry_id)
        hf.record_delivery(db, entry, sent, message)
        db.commit()
    return (hf.DONE if sent else hf.FAILED), message


def run_clover_entry(SessionFactory, entry_id, *, actor_id):
    with SessionFactory() as db:
        entry = db.get(hf.HireFlowEntry, entry_id)
        try:
            state = hf.clover_entry(db, entry, actor_id=actor_id, commit=db.commit)
        except ValueError as exc:
            db.rollback()
            return hf.FAILED, str(exc)
        message = entry.clover_entry_message
        db.commit()
    return state, message


def continue_entry(SessionFactory, entry_id, *, actor_id):
    """Run the steps still open after the card is known: invitation, then Clover at entry."""
    with SessionFactory() as db:
        entry = db.get(hf.HireFlowEntry, entry_id)
        ready, hirer_id = entry.status == hf.S_TRAINEE, entry.created_by_id
        clover_open = entry.clover_entry_state in (hf.PENDING, hf.FAILED, hf.UNCERTAIN, hf.WORKING)
    if not ready:
        return
    run_invitation(SessionFactory, entry_id, hirer_id=hirer_id)
    if clover_open:
        run_clover_entry(SessionFactory, entry_id, actor_id=actor_id)


def install(app, *, SessionFactory, secret=None):
    @app.post('/training/manage/enrollment/auto')
    def tw_enrollment_auto():
        key = secret or os.environ.get('RFONE_FLASK_SECRET_KEY') or app.secret_key
        if not key or isinstance(key, bytes):
            return jsonify(status='refused', message='Signing is not configured.'), 503
        body = request.get_data(cache=True)
        sent = request.headers.get('X-RFOne-Signature', '')
        if not sent or not hmac.compare_digest(sent, sign(key, body)):
            return jsonify(status='refused', message='Invalid signature.'), 403
        try:
            data = json.loads(body)
            selection_id, hirer_id, ts = int(data['selection_id']), int(data['actor_id']), int(data['ts'])
        except (ValueError, KeyError, TypeError):
            return jsonify(status='refused', message='Invalid request.'), 400
        if abs(time.time() - ts) > MAX_SKEW_SECONDS:
            return jsonify(status='refused', message='Request expired.'), 403

        with SessionFactory() as db:
            hirer = db.get(m.RFOneAccount, hirer_id)
            if not hirer or hirer.status != 'ACTIVE':
                return jsonify(status='refused', message='The account that sent to Training is not active.'), 403
            source = {r['id']: r for r in enroll.confirmed_candidates(db, hirer)}.get(selection_id)
            if not source:
                return jsonify(status='skipped', message='Not currently sent to Training, or not a position you manage.'), 409
            from rfone_data_store.selection import workspace_models as selection
            pc = db.get(selection.WorkspacePositionCandidate, selection_id)
            position = db.get(selection.WorkspacePosition, pc.position_id)
            try:
                entry, created = hf.start_from_selection(db, source=source, position=position, hirer_id=hirer.id)
                db.commit()
            except (ValueError, IntegrityError) as exc:
                db.rollback()
                return jsonify(status='skipped', message=str(exc) if isinstance(exc, ValueError) else
                               'Another session updated this person. Try again.'), 409
            entry_id = entry.id
        if created:
            continue_entry(SessionFactory, entry_id, actor_id=hirer_id)
        with SessionFactory() as db:
            entry = db.get(hf.HireFlowEntry, entry_id)
            steps = outcomes(entry)
        link = public_base() + entry_url(entry_id)
        status = 'sent' if created else 'already'
        return jsonify(status=status, entry_url=link, steps=steps,
                       message='' if created else hf._t('This person was already sent to Training.', 'Questa persona è già stata mandata al Training.'))
