# Run: python test_interview_email.py "<AWSSelection>/Selection"  (throwaway SQLite, fake people, nothing sent)
"""Interview emails go from rfone@romesflavours.com (RF-One Email Service), and staff get a copy of each booking."""
import os, re, sys, tempfile
from datetime import datetime, timedelta
from io import BytesIO
SEL = sys.argv[1]
TMP = tempfile.mkdtemp(prefix='interview_')
os.environ.update(RFONE_DATABASE_URL='sqlite:///' + (TMP + '/t.db').replace(os.sep, '/'), RFONE_SELECTION_UPLOAD_DIR=TMP + '/up',
                  RFONE_SELECTION_REQUIRE_RFONE_LOGIN='1', RFONE_WEB_BASE_URL='https://rfone.example.test',
                  RFONE_FLASK_SECRET_KEY='interview-check', RFONE_SELECTION_CV_RECEIPT_CENTRAL='1')
for k in ('RFONE_SELECTION_DOCUMENT_BUCKET', 'RFONE_PUBLIC_BASE_URL', 'RFONE_SELECTION_AI', 'RFONE_SELECTION_AI_CV',
          'RFONE_SMS_ORIGINATION_IDENTITY', 'RFONE_SELECTION_INTERVIEW_COPY', 'RFONE_SELECTION_STAFF_ALERTS',
          'RFONE_SELECTION_AUTO_REJECTION'):
    os.environ.pop(k, None)
os.chdir(SEL); sys.path[:0] = [SEL, os.path.join(os.path.dirname(SEL), 'RF-One Data Store')]
import app
from sqlalchemy import select
from rfone_data_store import models as m, rfone_account_service as accounts, rfone_web_session as shared, email_service as es
from rfone_data_store.selection import workspace_models as ws, requirements_service as req
from workspace import routes, careers, mail_delivery, interview_email
m.Base.metadata.create_all(app._engine)
codes = []
careers.deliver_code = lambda **k: codes.append(k['code'])
with app.SessionFactory() as db:
    owner = accounts.create_account(db, username='owner', display_name='Owner Example', password='synthetic-password-1',
                                    is_admin=True, email='owner@example.test')
    accounts.set_domain_access(db, account_id=owner.id, domain_code=routes.SELECTION_DOMAIN, enabled=True, role_code='OWNER')
    helper = accounts.create_account(db, username='helper', display_name='Helper Example', password='synthetic-password-2',
                                     is_admin=True, email='helper@example.test')
    accounts.set_domain_access(db, account_id=helper.id, domain_code=routes.SELECTION_DOMAIN, enabled=True, role_code='OWNER')
    db.commit()
    rid = routes._restaurant_id(db)
    r = req.create_requirement_set(db, restaurant_id=rid, name='Server', target_role='SERVER')
    snap = req.create_requirement_set_snapshot(db, r.id)
    p = ws.Position(title='Server', role_code='SERVER', location_label='Mount Dora', timezone='America/New_York', status='OPEN',
                    manager_account_id=owner.id, created_by_account_id=owner.id, requirement_set_id=r.id,
                    approved_snapshot_id=snap.id, headcount=4)
    db.add(p); db.commit()
    tok, pid = p.public_token, p.id
    oid, over, hid, hver = owner.id, owner.session_version, helper.id, helper.session_version


def apply(name, email):
    c = app.app.test_client(); job = f'/selection/jobs/{tok}'
    t = re.search(r'name="csrf_token" value="([^"]+)"', c.get(job).get_data(as_text=True)).group(1)
    c.post(f'{job}/account/code', data={'csrf_token': t, 'full_name': name, 'email': email, 'password': 'synthetic-pass-1', 'channel': 'EMAIL'})
    c.post(f'{job}/account/confirm', data={'csrf_token': t, 'email': email, 'code': codes[-1]})
    cv = f"{name}\n{email}\n\nEXPERIENCE\nServer, Trattoria Esempio, Orlando, FL | 2021 - 2024\n"
    c.post(job, data={'csrf_token': t, 'consent': '1', 'cv': (BytesIO(cv.encode()), 'resume.txt')}, content_type='multipart/form-data')
    with app.SessionFactory() as db:
        return db.scalars(select(ws.PositionCandidate.id).order_by(ws.PositionCandidate.id.desc())).first()


ana = apply('Ana Example', 'ana@example.test')
ben = apply('Ben Example', 'ben@example.test')


def staff_client(aid, ver):
    c = app.app.test_client()
    with c.session_transaction() as s:
        s[shared.SESSION_ACCOUNT_KEY] = aid; s[shared.SESSION_VERSION_KEY] = ver; s[shared.SESSION_CSRF_KEY] = 'csrf-x'
    return c


owner_c, helper_c = staff_client(oid, over), staff_client(hid, hver)
fails = 0


def check(cond, msg):
    global fails
    print(('PASS ' if cond else 'FAIL ') + msg); fails += 0 if cond else 1


def central(prefix):
    with app.SessionFactory() as db:
        return db.scalars(select(es.EmailRequest).where(es.EmailRequest.event.like(prefix + '%')).order_by(es.EmailRequest.created_at)).all()


def outbox():
    with app.SessionFactory() as db:
        return db.scalars(select(mail_delivery.EmailOutbox).where(~mail_delivery.EmailOutbox.source_key.like('cv-received:%'))).all()


def local_input(days, hour):
    return (datetime.now() + timedelta(days=days)).strftime('%Y-%m-%d') + f'T{hour:02d}:00'


cand = f'/selection/posizioni/{pid}/candidati/{ana}'
# 1 manager books -> copy to job owner; the booking itself stands
r = helper_c.post(f'{cand}/colloquio', data={'csrf_token': 'csrf-x', 'kind': 'IN_PERSON', 'duration': '15',
                                             'place': 'Mount Dora restaurant', 'starts_at': local_input(3, 15),
                                             'note': 'Bring ID', 'mode': 'book'})
with app.SessionFactory() as db:
    appts = db.scalars(select(ws.Appointment).where(ws.Appointment.position_candidate_id == ana)).all()
    invite = db.scalars(select(ws.Message).where(ws.Message.position_candidate_id == ana, ws.Message.kind == 'INVITE')).first()
check(r.status_code == 302 and len(appts) == 1, 'manager booking is saved')
copies = central('selection.interview_booked:')
check(sorted(c.recipient for c in copies) == ['helper@example.test', 'owner@example.test'],
      'booking copy goes to the job owner and the person who booked: %s' % sorted(c.recipient for c in copies))
body = copies[0].body if copies else ''
check('Ana Example' in copies[0].subject and 'in-person interview for Server at Mount Dora' in body, 'copy names candidate and job')
check('Mount Dora restaurant' in body and 'Bring ID' in body and 'Booked by: Helper Example' in body and '15 minutes' in body,
      'copy has place, notes, length and who booked')
check('ana@example.test' not in body and 'ana@example.test' not in copies[0].subject, 'copy has no candidate contact details')
check(f'/selection/posizioni/{pid}/candidati/{ana}' in body, 'copy links to the candidate in Selection')
check(copies[0].subject.endswith(', 3:00 PM EST'), 'time shows the time zone: ' + copies[0].subject)
print('---- MANAGER COPY ----\nSubject: ' + copies[0].subject + '\n' + body)
check(not central('selection.message:') and not outbox(), 'booking alone sends nothing to the candidate')

# 2 manager approves and sends the invite -> central (romesflavours.com), not rmaed.it outbox
r = owner_c.post(f'/selection/posizioni/{pid}/messaggi/{invite.id}', data={'csrf_token': 'csrf-x', 'action': 'send', 'body': invite.body})
msgs = central('selection.message:')
check(len(msgs) == 1 and msgs[0].recipient == 'ana@example.test' and msgs[0].event.endswith(f':{invite.id}'),
      'approved invite is queued in the RF-One Email Service for the candidate')
check(msgs and msgs[0].subject == "Rome's Flavours: Server" and msgs[0].body == invite.body.strip(), 'subject and text as approved')
check(not outbox(), 'nothing goes to the rmaed.it outbox')
page = owner_c.get(cand).get_data(as_text=True)
check('Email queued for delivery from rfone@romesflavours.com.' in page or 'Queued' in page, 'candidate page shows it queued')
check('Delivery status' in page and 'ana@example.test' in page, 'candidate page lists the delivery')
check('Send approved email' not in page, 'no second send button for the same message')
owner_c.post(f'/selection/posizioni/{pid}/messaggi/{invite.id}', data={'csrf_token': 'csrf-x', 'action': 'send'})
check(len(central('selection.message:')) == 1, 'pressing send again does not send twice')
with app.SessionFactory() as db:
    row = db.get(es.EmailRequest, msgs[0].id); row.status = 'ACCEPTED'; db.commit()
page = owner_c.get(cand).get_data(as_text=True)
check('Accepted by mail server' in page, 'accepted email shows as accepted on the candidate page')
with app.SessionFactory() as db:
    row = db.get(es.EmailRequest, msgs[0].id); row.status = 'FAILED'; row.error = 'smtp_rejected'; db.commit()
page = owner_c.get(cand).get_data(as_text=True)
check(r.status_code == 302 and 'Delivery failed' in page, 'failed email shows as failed, page still loads')

# 3 time-selection link: candidate picks -> confirmation via central + copy to owner and the sender of the link
candb = f'/selection/posizioni/{pid}/candidati/{ben}'
helper_c.post(f'{candb}/colloquio', data={'csrf_token': 'csrf-x', 'kind': 'PHONE', 'duration': '20', 'place': '',
                                          'slot': [local_input(4, 10), local_input(4, 11)], 'mode': 'offer'})
with app.SessionFactory() as db:
    offer = db.scalars(select(ws.SlotOffer).where(ws.SlotOffer.position_candidate_id == ben)).first()
    token, pick = offer.token, offer.slots[0].isoformat(timespec='minutes')
before = len(central('selection.interview_booked:'))
check(before == 2, 'offering times is not a booking (no copy yet)')
pub = app.app.test_client()
page = pub.get(f'/selection/interview/{token}').get_data(as_text=True)
t = re.search(r'name="csrf_token" value="([^"]+)"', page)
r = pub.post(f'/selection/interview/{token}', data={'csrf_token': t.group(1) if t else '', 'slot': pick})
conf = central('selection.interview_confirmation:')
check(len(conf) == 1 and conf[0].recipient == 'ben@example.test' and 'is confirmed for' in conf[0].body,
      'candidate confirmation goes through the RF-One Email Service')
check(conf and conf[0].subject == "Rome's Flavours: interview confirmation", 'confirmation subject')
new = central('selection.interview_booked:')[before:]
check(sorted(c.recipient for c in new) == ['helper@example.test', 'owner@example.test'],
      'candidate-picked time: copy to owner and the person who sent the link')
check(new and 'Booked by: the candidate, from the time-selection link' in new[0].body and 'phone interview' in new[0].body,
      'copy says the candidate chose it')
print('---- CANDIDATE-PICKED COPY ----\nSubject: ' + new[0].subject + '\n' + new[0].body if new else '')
check(not outbox(), 'still nothing in the rmaed.it outbox')

# 4 copy switch off: booking works, no copy
os.environ['RFONE_SELECTION_INTERVIEW_COPY'] = '0'
n = len(central('selection.interview_booked:'))
r = owner_c.post(f'{cand}/colloquio', data={'csrf_token': 'csrf-x', 'kind': 'PHONE', 'duration': '15', 'place': '',
                                            'starts_at': local_input(6, 9), 'mode': 'book'})
check(r.status_code == 302 and len(central('selection.interview_booked:')) == n, 'off switch: booking saved, no copy')
os.environ.pop('RFONE_SELECTION_INTERVIEW_COPY')

# 5 copy failure never blocks the booking
orig = es.enqueue
def broken(*a, **k): raise RuntimeError('email service down')
es.enqueue = broken
with app.SessionFactory() as db:
    count = db.query(ws.Appointment).count()
r = owner_c.post(f'{cand}/colloquio', data={'csrf_token': 'csrf-x', 'kind': 'PHONE', 'duration': '15', 'place': '',
                                            'starts_at': local_input(7, 9), 'mode': 'book'})
es.enqueue = orig
with app.SessionFactory() as db:
    check(r.status_code == 302 and db.query(ws.Appointment).count() == count + 1, 'email service down: booking still saved')

# 6 central switch off: old rmaed.it outbox, as before
os.environ['RFONE_SELECTION_CV_RECEIPT_CENTRAL'] = '0'
with app.SessionFactory() as db:
    msg = db.scalars(select(ws.Message).where(ws.Message.position_candidate_id == ana, ws.Message.status == 'DRAFT')).first()
if msg:
    owner_c.post(f'/selection/posizioni/{pid}/messaggi/{msg.id}', data={'csrf_token': 'csrf-x', 'action': 'send', 'body': msg.body})
check(msg is not None and len(outbox()) == 1 and outbox()[0].message_id == msg.id, 'with the Email Service off, the old outbox is used')
page = owner_c.get(cand).get_data(as_text=True)
check(page.count('Delivery status') == 1 and 'Queued' in page, 'page shows the old-outbox delivery')

# 7 US date format: 12/07/26 + time list, and bad dates are refused
from zoneinfo import ZoneInfo
with app.SessionFactory() as db:
    tz = db.get(ws.Position, pid).timezone
    count = db.query(ws.Appointment).count()
day = datetime.now() + timedelta(days=9)
page = owner_c.get(cand).get_data(as_text=True)
check('placeholder="MM/DD/YY"' in page and '<option value="14:00">2:00 PM</option>' in page
      and 'datetime-local' not in page, 'form asks MM/DD/YY and offers 2:00 PM')
r = owner_c.post(f'{cand}/colloquio', data={'csrf_token': 'csrf-x', 'kind': 'PHONE', 'duration': '15', 'place': '',
                                            'starts_at_date': day.strftime('%m/%d/%y'), 'starts_at_time': '14:00',
                                            'mode': 'book'})
with app.SessionFactory() as db:
    a = db.scalars(select(ws.Appointment).order_by(ws.Appointment.id.desc())).first()
    local = a.starts_at.replace(tzinfo=ZoneInfo('UTC')).astimezone(ZoneInfo(tz))
    check(db.query(ws.Appointment).count() == count + 1 and local.strftime('%m/%d/%y %H:%M') == day.strftime('%m/%d/%y') + ' 14:00',
          'MM/DD/YY + 2:00 PM booked as that day at 14:00 local')
page = owner_c.get(cand).get_data(as_text=True)
check(day.strftime('%m/%d/%y') + ' 02:00 PM' in page, 'booked time shown as MM/DD/YY 02:00 PM')
r = owner_c.post(f'{cand}/colloquio', data={'csrf_token': 'csrf-x', 'kind': 'PHONE', 'duration': '15', 'place': '',
                                            'starts_at_date': '13/25/26', 'starts_at_time': '14:00', 'mode': 'book'})
with app.SessionFactory() as db:
    check(db.query(ws.Appointment).count() == count + 1, 'impossible date 13/25/26 refused')
r = owner_c.post(f'{cand}/colloquio', data={'csrf_token': 'csrf-x', 'kind': 'PHONE', 'duration': '15', 'place': '',
                                            'slot_date': [day.strftime('%m/%d/%Y'), '', ''], 'slot_time': ['10:30', '', ''],
                                            'mode': 'offer'})
with app.SessionFactory() as db:
    o = db.scalars(select(ws.SlotOffer).order_by(ws.SlotOffer.id.desc())).first()
    check(o is not None and len(o.slots) == 1, 'offer with one MM/DD/YYYY time saved')

print('\n%d failed' % fails)
sys.exit(1 if fails else 0)
