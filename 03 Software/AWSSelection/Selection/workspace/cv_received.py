"""Automatic "we received your résumé" email, once per person per Job.

Sent when a candidate uploads a résumé on the job page and when staff upload
résumés. It goes through the same outbox as every other candidate email, so
the existing mail worker delivers it. It never blocks or undoes an upload:
if there is no valid email address, or anything fails, the upload stands and
no email is queued.
"""
from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime as _dt, timedelta, timezone as _tz

from rfone_data_store.selection import persistence, workspace_models as ps
from . import mail_delivery

log = logging.getLogger(__name__)
SUBJECT = "Rome's Flavours: we received your résumé"
PREFIX = "cv-received:"
# Staff uploads wait before sending, so a CV uploaded by mistake can still be deleted (with its unsent email).
STAFF_DELAY = timedelta(minutes=15)
# RF-One Email Service (shared, deployed by Pino). Off until activation is authorized: the receipt then
# goes through Selection's existing outbox as before. On: through the central service, never both.
CENTRAL_SWITCH = 'RFONE_SELECTION_CV_RECEIPT_CENTRAL'
CENTRAL_DOMAIN = 'SELECTION'
CENTRAL_EVENT = 'selection.cv_received:'


def central_enabled():
    return os.environ.get(CENTRAL_SWITCH, '').strip() == '1'


def central_event(position_id, pc_id):
    return f"{CENTRAL_EVENT}{position_id}:{pc_id}"


def _central_sent(db, position_id, email):
    """Any central receipt for this person and Job, whatever its state."""
    from rfone_data_store import email_service as es
    from sqlalchemy import select as _select
    return db.scalar(_select(es.EmailRequest.id).where(
        es.EmailRequest.domain == CENTRAL_DOMAIN, es.EmailRequest.recipient == email,
        es.EmailRequest.event.like(f"{CENTRAL_EVENT}{position_id}:%")).limit(1)) is not None


def central_requests_for(db, pc):
    from rfone_data_store import email_service as es
    from sqlalchemy import select as _select
    return list(db.scalars(_select(es.EmailRequest).where(
        es.EmailRequest.domain == CENTRAL_DOMAIN, es.EmailRequest.event == central_event(pc.position_id, pc.id))))


def _name(db, pc):
    account = db.get(ps.CandidateAccount, pc.candidate_account_id) if pc.candidate_account_id else None
    candidate = persistence.get_candidate(db, pc.candidate_id)
    full = (account.full_name if account else None) or pc.declared_name or (candidate.full_name if candidate else None) or ''
    parts = full.split()
    first = parts[0].strip(",.;:()[]'\"") if parts else ''
    # An initial ("C", "Cg") is not a name: the email then says "Hello,".
    if len(first) < 2 or not any(ch in 'aeiouyàèéìòù' for ch in first.lower()):
        return ''
    return first.capitalize() if first.isupper() or first.islower() else first


QUESTIONS_STEP = ("One more step, please: answer a few short questions about your availability and your drive to "
                  "the restaurant. It takes about 2 minutes and you don't need to create an account:\n{link}\n\n")


def body(first_name, title, location, questions_link=None):
    where = "Rome’s Flavours" + (f" {location}" if location else '')
    greeting = f"Hi {first_name}," if first_name else "Hello,"
    return (f"{greeting}\n\n"
            f"Thank you for your interest in joining the team at {where}! "
            f"We're delighted you took the time to apply for our {title} position.\n\n"
            "We've received your résumé, and our team will be taking a look at your experience and qualifications. "
            "If it looks like you could be a great fit for our team, we'll be in touch to discuss the next steps. "
            "If we need any additional information, we'll reach out as well.\n\n"
            + (QUESTIONS_STEP.format(link=questions_link) if questions_link else '') +
            "We appreciate your interest in being part of Rome’s Flavours and look forward to the possibility "
            "of welcoming you to our team!\n\n"
            "Warm regards,\n"
            "The Rome’s Flavours Team")


def _questions_link(db, position, pc):
    """Candidates uploaded by staff never saw the online questions: their email carries the link.
    Never blocks the email: without a link it goes out as before."""
    if pc.candidate_account_id is not None or position.status != ps.OPEN:
        return None
    try:
        from .careers import questions_link
        return questions_link(position, pc)
    except Exception:
        log.exception('cv_received: no questions link for position_candidate %s', pc.id)
        return None


def source_key(position_id, email):
    return f"{PREFIX}{position_id}:{hashlib.sha256(email.encode()).hexdigest()[:40]}"


def queue(db, pc_id, delay=None):
    """Queue the email for this application and commit it. Returns True when queued now."""
    try:
        pc = db.get(ps.PositionCandidate, pc_id)
        position = db.get(ps.Position, pc.position_id) if pc else None
        email = mail_delivery.email_for(db, pc) if position else None
        if not email:
            return False
        key = source_key(position.id, email)
        # Once per person per Job across both paths: an email already queued or sent by either never repeats.
        if db.query(mail_delivery.EmailOutbox.id).filter_by(source_key=key).first():
            return False
        text = body(_name(db, pc), (position.title or 'open').strip(), (position.location_label or '').strip(),
                    _questions_link(db, position, pc))
        if central_enabled():
            if _central_sent(db, position.id, email):
                return False
            from rfone_data_store import email_service as es
            from sqlalchemy import update as _update
            request = es.enqueue(db, domain=CENTRAL_DOMAIN, recipient=email, subject=SUBJECT, body=text,
                                 event=central_event(position.id, pc.id), dedup_key=f"cv_received:{pc.id}:v1")
            if delay:   # only a request not yet picked up by the worker is held back
                db.execute(_update(es.EmailRequest).where(es.EmailRequest.id == request.id,
                    es.EmailRequest.status == 'QUEUED', es.EmailRequest.attempts == 0)
                    .values(available_at=_dt.now(_tz.utc) + delay))
            db.commit()
            return True
        row = mail_delivery.enqueue(db, pc=pc, source_key=key, subject=SUBJECT, body=text)
        if delay:
            row.next_attempt_at = ps.utcnow() + delay
        db.commit()
        return True
    except Exception:   # never let the courtesy email break an upload
        db.rollback()
        log.exception('cv_received: email not queued for position_candidate %s', pc_id)
        return False


# ---------------------------------------------------------------------------
# One-time catch-up: the same email for CVs of Jobs opened since a date
# (candidates who applied before the email existed). Owner only; the page
# lists who would get it, and nothing is sent until the Owner presses Send.
# ---------------------------------------------------------------------------
from datetime import datetime
from flask import abort, flash, redirect, render_template_string, request, url_for
from sqlalchemy import select
from .action_models import ActionRun
from .routes import access_required, bp

CATCH_UP_FROM_UTC = datetime(2026, 11, 14, 5, 0)   # 14 Nov 2026, midnight in Florida
CATCH_UP_SPACING = timedelta(seconds=30)            # gentle on the mail server


def catch_up_list(db):
    """Candidates of Jobs created since 14 Nov who never heard from us: no email of any kind, no
    message, no decision or board action, no interview offered or booked, and a valid address.
    One row per person per Job."""
    contacted = set()
    for model in (mail_delivery.EmailOutbox, ps.Message, ps.Decision, ps.Appointment, ps.SlotOffer, ActionRun):
        contacted.update(db.scalars(select(model.position_candidate_id)).all())
    if central_enabled():   # receipts already in the central service count as contact
        from rfone_data_store import email_service as es
        for event in db.scalars(select(es.EmailRequest.event).where(es.EmailRequest.domain == CENTRAL_DOMAIN,
                                                                    es.EmailRequest.event.like(CENTRAL_EVENT + '%'))):
            try:
                contacted.add(int(event.rsplit(':', 1)[1]))
            except ValueError:
                pass
    rows, seen = [], set()
    jobs = db.scalars(select(ps.Position).where(ps.Position.created_at >= CATCH_UP_FROM_UTC)).all()
    for position in jobs:
        for pc in db.scalars(select(ps.PositionCandidate).where(ps.PositionCandidate.position_id == position.id)
                             .order_by(ps.PositionCandidate.id)).all():
            if pc.id in contacted:
                continue
            email = mail_delivery.email_for(db, pc)
            if not email or (position.id, email) in seen:
                continue
            # The same person already has this Job's receipt (another CV of theirs): nothing would be sent.
            if db.query(mail_delivery.EmailOutbox.id).filter_by(source_key=source_key(position.id, email)).first() \
                    or (central_enabled() and _central_sent(db, position.id, email)):
                continue
            seen.add((position.id, email))
            rows.append({'pc': pc, 'position': position, 'email': email, 'name': _name(db, pc) or '(no name)'})
    return rows


_PAGE = """{% extends 'workspace/base.html' %}
{% block title %}Catch-up: we received your résumé{% endblock %}
{% block content %}
<h1>Catch-up: "we received your résumé"</h1>
<p>Candidates of Jobs created since 14 Nov 2026 who have not heard from us yet. Anyone with an email,
a message, a decision, a board action or an interview is left out. Each person gets the email once per Job.</p>
{% if rows %}
<form method="post"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
<p><strong>{{ rows|length }}</strong> candidates will get the email.
<button type="submit" class="btn">Send to these {{ rows|length }}</button></p></form>
<table><thead><tr><th>Job</th><th>Location</th><th>Name</th><th>Email</th><th>Added</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{ r.position.title }}</td><td>{{ r.position.location_label or '' }}</td><td>{{ r.name }}</td>
<td>{{ r.email }}</td><td>{{ r.pc.added_at.strftime('%d %b') }}</td></tr>{% endfor %}</tbody></table>
{% else %}<p>Nobody is waiting: every candidate of these Jobs has already heard from us.</p>{% endif %}
{% endblock %}"""


@bp.route('/cv-received/catch-up', methods=['GET', 'POST'])
@access_required
def cv_received_catch_up(db, actor):
    if not actor.is_owner:
        abort(403)
    if request.method == 'POST':
        rows = catch_up_list(db)   # recomputed now: never trusts the page that was shown
        sent = 0
        for i, r in enumerate(rows):
            if queue(db, r['pc'].id, delay=CATCH_UP_SPACING * i):
                sent += 1
        for position_id in sorted({r['position'].id for r in rows}):   # one history line per Job
            n = sum(1 for r in rows if r['position'].id == position_id)
            ps.log_event(db, position_id=position_id, kind='CV_RECEIVED_CATCH_UP', actor_id=actor.id, actor_name=actor.name,
                         detail=f'Catch-up "we received your résumé": email queued for {n} candidates')
        db.commit()
        flash(f'{sent} emails queued. They go out over the next {max(1, (sent * 30) // 60)} minutes.')
        return redirect(url_for('positions.cv_received_catch_up'))
    return render_template_string(_PAGE, actor=actor, rows=catch_up_list(db), section='selection')


# ---------------------------------------------------------------------------
# Short questions for candidates already uploaded (before the email had the
# link). Same rule as the catch-up: the page lists who would get it, and
# nothing is sent until someone who manages the Job presses Send.
# ---------------------------------------------------------------------------
INVITE_SUBJECT = "Rome's Flavours: a few quick questions about your application"
INVITE_PREFIX = 'questions-invite:'
INVITE_EVENT = 'selection.questions_invite:'


def invite_body(first_name, title, location, link):
    where = "Rome’s Flavours" + (f" {location}" if location else '')
    greeting = f"Hi {first_name}," if first_name else "Hello,"
    return (f"{greeting}\n\n"
            f"Thank you again for applying for our {title} position at {where}.\n\n"
            "To help us review your application, please answer a few short questions about your availability "
            "and your drive to the restaurant. It takes about 2 minutes and you don't need to create an account:\n"
            f"{link}\n\n"
            "Warm regards,\n"
            "The Rome’s Flavours Team")


def _invited(db, position_id, pc_id):
    if db.query(mail_delivery.EmailOutbox.id).filter_by(source_key=f"{INVITE_PREFIX}{pc_id}").first():
        return True
    if central_enabled():
        from rfone_data_store import email_service as es
        return db.scalar(select(es.EmailRequest.id).where(es.EmailRequest.domain == CENTRAL_DOMAIN,
            es.EmailRequest.event == f"{INVITE_EVENT}{position_id}:{pc_id}").limit(1)) is not None
    return False


def invite_list(db, position):
    """Candidates uploaded by staff, with an email, who have not sent their answers and were not invited yet."""
    from . import engine
    rows = []
    if position.status != ps.OPEN:
        return rows
    for pc in db.scalars(select(ps.PositionCandidate).where(ps.PositionCandidate.position_id == position.id,
                                                           ps.PositionCandidate.candidate_account_id.is_(None))
                         .order_by(ps.PositionCandidate.id)).all():
        application = engine.candidate_application(db, pc.id)
        if application is not None and application.status == ps.A_SUBMITTED:
            continue
        email = mail_delivery.email_for(db, pc)
        if not email or _invited(db, position.id, pc.id):
            continue
        rows.append({'pc': pc, 'email': email, 'name': _name(db, pc) or '(no name)'})
    return rows


def send_invite(db, position, pc, email, delay=None):
    from .careers import questions_link
    link = questions_link(position, pc)
    text = invite_body(_name(db, pc), (position.title or 'open').strip(), (position.location_label or '').strip(), link)
    if central_enabled():
        from rfone_data_store import email_service as es
        from sqlalchemy import update as _update
        request_row = es.enqueue(db, domain=CENTRAL_DOMAIN, recipient=email, subject=INVITE_SUBJECT, body=text,
                                 event=f"{INVITE_EVENT}{position.id}:{pc.id}", dedup_key=f"questions_invite:{pc.id}:v1")
        if delay:
            db.execute(_update(es.EmailRequest).where(es.EmailRequest.id == request_row.id,
                es.EmailRequest.status == 'QUEUED', es.EmailRequest.attempts == 0)
                .values(available_at=_dt.now(_tz.utc) + delay))
        return True
    row = mail_delivery.enqueue(db, pc=pc, source_key=f"{INVITE_PREFIX}{pc.id}", subject=INVITE_SUBJECT, body=text)
    if delay:
        row.next_attempt_at = ps.utcnow() + delay
    return True


_INVITE_PAGE = """{% extends 'workspace/base.html' %}
{% block title %}Send the short questions{% endblock %}
{% block content %}
<h1>Send the short questions: {{ position.title }}{% if position.location_label %}, {{ position.location_label }}{% endif %}</h1>
<p>Candidates you uploaded (from Indeed, email or in person) never saw the application questions, so rules such as
drive time cannot be decided for them. This email gives each of them a private link to answer the same short
questions, without creating an account. When someone answers, the AI reads their résumé again together with the answers.
New uploads get the link automatically in the "we received your résumé" email.</p>
{% if rows %}
<form method="post"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
<p><strong>{{ rows|length }}</strong> candidates will get the email.
<button type="submit" class="btn">Send to these {{ rows|length }}</button></p></form>
<details><summary>Preview of the email</summary><pre style="white-space:pre-wrap">{{ preview }}</pre></details>
<table><thead><tr><th>Name</th><th>Email</th><th>Added</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{ r.name }}</td><td>{{ r.email }}</td><td>{{ r.pc.added_at.strftime('%d %b') }}</td></tr>{% endfor %}</tbody></table>
{% else %}<p>Nobody is waiting: every uploaded candidate of this Job has answered or was already sent the questions.</p>{% endif %}
<p><a href="{{ url_for('positions.position_detail', position_id=position.id, tab='candidature') }}">Back to the candidates</a></p>
{% endblock %}"""


@bp.route('/posizioni/<int:position_id>/domande-brevi', methods=['GET', 'POST'])
@access_required
def questions_invite(db, actor, position_id):
    position = db.get(ps.Position, position_id)
    if position is None:
        abort(404)
    if not actor.can_edit(position):
        abort(403)
    if request.method == 'POST':
        rows = invite_list(db, position)   # recomputed now: never trusts the page that was shown
        sent = 0
        for i, r in enumerate(rows):
            try:
                with db.begin_nested():
                    send_invite(db, position, r['pc'], r['email'], delay=CATCH_UP_SPACING * i)
                sent += 1
            except Exception:
                log.exception('questions invite not queued for position_candidate %s', r['pc'].id)
        if sent:
            ps.log_event(db, position_id=position.id, kind='QUESTIONS_INVITE', actor_id=actor.id, actor_name=actor.name,
                         detail=f'Short questions emailed to {sent} uploaded candidates')
        db.commit()
        flash(f'{sent} emails queued. They go out over the next {max(1, (sent * 30) // 60)} minutes.')
        return redirect(url_for('positions.questions_invite', position_id=position.id))
    rows = invite_list(db, position)
    preview = invite_body('Alex', (position.title or 'open').strip(), (position.location_label or '').strip(),
                          '(private link for each candidate)')
    return render_template_string(_INVITE_PAGE, actor=actor, position=position, rows=rows, preview=preview,
                                  section='selection')
