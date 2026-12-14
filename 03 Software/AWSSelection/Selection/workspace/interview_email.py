"""Interview emails go from rfone@romesflavours.com, and staff get a copy of each booking.

1. Candidate emails: a message the manager approves and sends from the
   candidate page (interview invite, proposed times, cancellation...) and the
   confirmation a candidate gets after picking a time from the link. These used
   to go through the rmaed.it outbox, which Gmail puts in spam. When the RF-One
   Email Service is on for Selection (RFONE_SELECTION_CV_RECEIPT_CENTRAL=1, the
   same switch as the résumé receipt), they go through it instead. Otherwise the
   old outbox is used, exactly as before.
2. Manager copy: when an interview is booked, by a manager or by the candidate
   through the time-selection link, the job's owner and the person who booked
   (or who sent the link) get one email with the candidate's name, the job, the
   date and time, and a link to the candidate in Selection. No contact details
   go in it. Needs the Email Service on; RFONE_SELECTION_INTERVIEW_COPY=0 turns
   it off. It can never block or undo a booking: any failure is logged.
"""
from __future__ import annotations

import logging
import os
from types import SimpleNamespace

from sqlalchemy import select

from rfone_data_store.selection import workspace_models as ps
from . import cv_received, mail_delivery, staff_alerts

log = logging.getLogger(__name__)

DOMAIN = cv_received.CENTRAL_DOMAIN
EVENT_MESSAGE = 'selection.message:'
EVENT_CONFIRMATION = 'selection.interview_confirmation:'
EVENT_COPY = 'selection.interview_booked:'
COPY_SWITCH = 'RFONE_SELECTION_INTERVIEW_COPY'

# Central statuses shown with the candidate page's delivery labels.
_LABEL_FOR = {'QUEUED': 'QUEUED', 'SENDING': 'SENDING', 'RETRY': 'QUEUED', 'ACCEPTED': 'SENT',
              'FAILED': 'FAILED', 'UNCERTAIN': 'UNKNOWN', 'CANCELLED': 'CANCELLED'}


def central():
    return cv_received.central_enabled()


def copy_enabled():
    return central() and (os.environ.get(COPY_SWITCH) or '1').strip() != '0'


def message_subject(position):
    return f"Rome's Flavours: {position.title}"


def _enqueue(db, pc, *, subject, body, event, dedup_key):
    email = mail_delivery.email_for(db, pc)
    if not email:
        raise ValueError('The candidate does not have a valid email address.')
    if not body.strip() or len(body) > 16000:
        raise ValueError('Check the message text (up to 16000 characters).')
    from rfone_data_store import email_service as es
    return es.enqueue(db, domain=DOMAIN, recipient=email, subject=subject[:250], body=body.strip(),
                      event=event, dedup_key=dedup_key)


def send_message(db, position, pc, message):
    """Queue an approved candidate message. Returns a row with .status as the delivery labels know it."""
    if not central():
        return mail_delivery.enqueue_message(db, position, pc, message)
    if message.status != 'APPROVED':
        raise ValueError('Approve the message before sending.')
    row = _enqueue(db, pc, subject=message_subject(position), body=message.body,
                   event=f"{EVENT_MESSAGE}{position.id}:{pc.id}:{message.id}", dedup_key=f"message:{message.id}:v1")
    return SimpleNamespace(status=_LABEL_FOR.get(row.status, 'QUEUED'), fresh=row.attempts == 0 and row.status == 'QUEUED')


def send_confirmation(db, position, pc, appointment, body):
    """Queue the confirmation for a time the candidate chose from the link."""
    subject = "Rome's Flavours: interview confirmation"
    if not central():
        return mail_delivery.enqueue(db, pc=pc, source_key=f'appointment:{appointment.id}:confirmation',
                                     subject=subject, body=body)
    return _enqueue(db, pc, subject=subject, body=body,
                    event=f"{EVENT_CONFIRMATION}{position.id}:{pc.id}:{appointment.id}",
                    dedup_key=f"interview_confirmation:{appointment.id}:v1")


def deliveries(db, pc):
    """Old outbox rows plus central interview emails for one application, newest first, in one shape."""
    rows = [SimpleNamespace(id=r.id, central=False, status=r.status, recipient=r.recipient, subject=r.subject,
                            sent_at=r.sent_at, last_error=r.last_error, message_id=r.message_id, created=r.created_at)
            for r in mail_delivery.rows_for(db, pc.id)]
    if not central():
        return rows
    from rfone_data_store import email_service as es
    E = es.EmailRequest
    found = db.scalars(select(E).where(E.domain == DOMAIN, E.event.like(f"{EVENT_MESSAGE}{pc.position_id}:{pc.id}:%")
                                       | E.event.like(f"{EVENT_CONFIRMATION}{pc.position_id}:{pc.id}:%"))).all()
    for r in found:
        message_id = None
        if r.event.startswith(EVENT_MESSAGE):
            try:
                message_id = int(r.event.rsplit(':', 1)[1])
            except ValueError:
                pass
        status = _LABEL_FOR.get(r.status, 'QUEUED')
        rows.append(SimpleNamespace(id=r.id, central=True, status=status, recipient=r.recipient, subject=r.subject,
                                    sent_at=r.updated_at if status == 'SENT' else None,
                                    last_error=('Delivery failed: ' + r.error) if r.error and status == 'FAILED' else None,
                                    message_id=message_id, created=r.created_at))
    key = lambda d: (d.created.replace(tzinfo=None) if d.created and d.created.tzinfo else d.created) or ps.utcnow()
    return sorted(rows, key=key, reverse=True)


def _what(appointment):
    return {ps.K_PHONE: 'phone interview', ps.K_IN_PERSON: 'in-person interview'}.get(appointment.kind, 'interview')


def copy_email(*, name, position, appointment, when, booked_by, link):
    subject = f"Interview booked: {name}, {when}"
    lines = [f"{name}: {_what(appointment)} for {position.title}"
             + (f" at {position.location_label}" if position.location_label else '') + ".", "",
             f"When: {when}",
             f"Length: {appointment.duration_min} minutes"]
    if appointment.place:
        lines.append(f"Place / phone: {appointment.place}")
    if appointment.note and appointment.booked_by != 'CANDIDATE':
        lines.append(f"Notes: {appointment.note}")
    lines.append(f"Booked by: {booked_by}")
    lines.append("")
    if appointment.booked_by == 'CANDIDATE':
        lines.append("The candidate chose this time from the link and got a confirmation email.")
    else:
        lines.append("The candidate hears about it only when the invitation on the candidate page is approved and sent.")
    lines += ["", "Open the candidate in Selection:", link]
    return subject[:250], "\n".join(lines) + "\n"


def booking_copy(db, position, pc, appointment, *, booked_by, also_account_id=None):
    """Email the job's owner and the person who booked. Never raises; uses a savepoint so the booking stands."""
    if not copy_enabled():
        return 0
    try:
        from rfone_data_store import email_service as es
        from rfone_data_store import display_format
        with db.begin_nested():
            when = display_format.local_datetime(appointment.starts_at, position.timezone, '%a %d %b, %I:%M %p',
                                                 with_zone=True).replace(', 0', ', ')
            subject, body = copy_email(name=staff_alerts._name(db, pc), position=position, appointment=appointment,
                                       when=when, booked_by=booked_by,
                                       link=staff_alerts._link(position.id, pc.id))
            ids = [i for i in (position.manager_account_id, also_account_id) if i]
            sent = 0
            for account in staff_alerts._accounts(db, ids=ids):
                es.enqueue(db, domain=DOMAIN, recipient=staff_alerts._email(account), subject=subject, body=body,
                           event=f"{EVENT_COPY}{position.id}:{pc.id}:{appointment.id}",
                           dedup_key=f"interview_booked:{appointment.id}:{account.id}:v1")
                sent += 1
        return sent
    except Exception:
        log.exception('interview_email: booking copy not queued for appointment %s', getattr(appointment, 'id', None))
        return 0
