# Run: python test_short_questions.py "<AWSSelection>/Selection"  (throwaway SQLite, fake people, nothing sent)
"""Uploaded candidates (Indeed, email, walk-ins) get a private link to the short questions; their answers
reach the CV screening; a rule waiting for an answer nobody was asked does not make them To clarify."""
import os, re, sys, tempfile, json
from io import BytesIO
SEL = sys.argv[1]
TMP = tempfile.mkdtemp(prefix='shortq_')
os.environ.update(RFONE_DATABASE_URL='sqlite:///' + (TMP + '/t.db').replace(os.sep, '/'), RFONE_SELECTION_UPLOAD_DIR=TMP + '/up',
                  RFONE_SELECTION_REQUIRE_RFONE_LOGIN='1', RFONE_WEB_BASE_URL='https://rfone.example.test',
                  RFONE_FLASK_SECRET_KEY='shortq-check', RFONE_SELECTION_CV_RECEIPT_CENTRAL='1',
                  RFONE_SELECTION_RULE_AI_PROVIDER='openai', RFONE_SELECTION_OPENAI_MODEL='test-model',
                  RFONE_SELECTION_OPENAI_API_KEY='test-dummy-no-calls')
for k in ('RFONE_SELECTION_DOCUMENT_BUCKET', 'RFONE_PUBLIC_BASE_URL', 'RFONE_SELECTION_AI', 'RFONE_SELECTION_AI_CV',
          'RFONE_SMS_ORIGINATION_IDENTITY', 'RFONE_SELECTION_ARUBA_KEY'):
    os.environ.pop(k, None)
os.chdir(SEL); sys.path[:0] = [SEL, os.path.join(os.path.dirname(SEL), 'RF-One Data Store')]
import app
from sqlalchemy import select
from rfone_data_store import models as m, rfone_account_service as accounts, rfone_web_session as shared, email_service as es
from rfone_data_store.selection import workspace_models as ws, requirements_service as req
from workspace import routes, careers, cv_received, cv_delete, incremental_rules as ir, engine
from workspace import conversational_rules as cr, candidate_review, rule_ai, position_settings
m.Base.metadata.create_all(app._engine)
codes = []
careers.deliver_code = lambda **k: codes.append(k['code'])
fails = 0
def path(u):
    from urllib.parse import urlparse
    q = urlparse(u).path
    return q if q.startswith('/selection/') else '/selection' + q
def check(cond, msg):
    global fails
    print(('PASS ' if cond else 'FAIL ') + msg); fails += 0 if cond else 1

with app.SessionFactory() as db:
    owner = accounts.create_account(db, username='giovanna', display_name='Giovanna Example', password='synthetic-password-1', is_admin=True)
    accounts.set_domain_access(db, account_id=owner.id, domain_code=routes.SELECTION_DOMAIN, enabled=True, role_code='OWNER')
    db.commit()
    rid = routes._restaurant_id(db)
    r = req.create_requirement_set(db, restaurant_id=rid, name='Server', target_role='SERVER')
    snap = req.create_requirement_set_snapshot(db, r.id)
    p = ws.Position(title='Server', role_code='SERVER', location_label='Mount Dora', timezone='America/New_York', status='OPEN',
                    manager_account_id=owner.id, created_by_account_id=owner.id, requirement_set_id=r.id,
                    approved_snapshot_id=snap.id, headcount=4, approved_questions_json=json.dumps(['Are you available to work weekends?']))
    db.add(p); db.commit(); tok, pid, oid, over = p.public_token, p.id, owner.id, owner.session_version

staff = app.app.test_client()
with staff.session_transaction() as s:
    s[shared.SESSION_ACCOUNT_KEY] = oid; s[shared.SESSION_VERSION_KEY] = over; s[shared.SESSION_CSRF_KEY] = 'csrf-x'

def upload(name, email):
    cv = f"{name}\n{email}\n\nEXPERIENCE\nServer, Trattoria Esempio, Orlando, FL | 2021 - 2024\n"
    staff.post(f'/selection/posizioni/{pid}/sp/upload', data={'csrf_token': 'csrf-x', 'cv': (BytesIO(cv.encode()), f'{name}.txt')},
               content_type='multipart/form-data')
    with app.SessionFactory() as db:
        return db.scalars(select(ws.PositionCandidate.id).order_by(ws.PositionCandidate.id.desc())).first()

def receipt(pc_id):
    with app.SessionFactory() as db:
        return db.scalars(select(es.EmailRequest).where(es.EmailRequest.event == cv_received.central_event(pid, pc_id))).first()

# --- 1. upload: the receipt carries a private link, nothing else is written -----------------------
ann = upload('Ann Upload', 'ann@example.test')
rec = receipt(ann)
check(rec is not None, 'uploaded candidate gets the "we received your résumé" email')
print('EMAIL BODY >>>\n' + (rec.body if rec else '(none)') + '\n<<<')
link = re.search(r'https?://[^/\s]+/selection/questions/(\S+)', rec.body if rec else '')
check(link is not None, 'the email has the private link to the short questions')
check(link is not None and 'about 2 minutes' in rec.body and "don't need to create an account" in rec.body, 'the email says it is short and needs no account')
with app.SessionFactory() as db:
    check(engine.candidate_application(db, ann) is None, 'nothing is written until the candidate opens the link')
    pc = db.get(ws.PositionCandidate, ann)
    check(not any('online application' in x for x in cv_delete.blockers(db, [pc])[ann]), 'a résumé uploaded by mistake can still be deleted')
qurl = '/selection/questions/' + link.group(1)

# --- 2. the candidate answers from the link, no account ---------------------------------------------
cand = app.app.test_client()
page = cand.get(qurl).get_data(as_text=True)
check('Are you available to work weekends?' in page, 'link opens the job questions')
check('about 2 minutes' in page and 'open the link in our email again' in page, 'page explains it is short and how to come back')
t = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
cand.post(qurl, data={'csrf_token': t, 'index': 0, 'answer': 'Yes, weekends are fine.', 'action': 'next'})
page = cand.get(qurl).get_data(as_text=True)
check('About how many minutes is your drive, one way, from where you live to our Mount Dora restaurant?' in page, 'drive-time question is asked')
cand.post(qurl, data={'csrf_token': t, 'index': 1, 'answer': 'About 25 minutes', 'action': 'next'})
cand.post(qurl, data={'csrf_token': t, 'action': 'submit'})
with app.SessionFactory() as db:
    a = engine.candidate_application(db, ann)
    check(a is not None and a.status == ws.A_SUBMITTED, 'answers sent')
    text = ir.cv_input(db, db.get(ws.PositionCandidate, ann))[0]
    check('A: About 25 minutes' in text and 'A: Yes, weekends are fine.' in text, 'the CV screening now reads the answers')
check('Thank you' in cand.get(qurl).get_data(as_text=True), 'link afterwards shows thank you')
check(cand.get('/selection/questions/not-a-real-link').status_code == 404, 'a made-up link opens nothing')
check(cand.get(qurl[:-3] + 'abc').status_code == 404, 'a changed link opens nothing')

# --- 3. online applicants: no link (they answer in their signed-in application) ----------------------
c = app.app.test_client(); job = f'/selection/jobs/{tok}'
t2 = re.search(r'name="csrf_token" value="([^"]+)"', c.get(job).get_data(as_text=True)).group(1)
c.post(f'{job}/account/code', data={'csrf_token': t2, 'full_name': 'Olive Online', 'email': 'olive@example.test', 'password': 'synthetic-pass-1', 'channel': 'EMAIL'})
c.post(f'{job}/account/confirm', data={'csrf_token': t2, 'email': 'olive@example.test', 'code': codes[-1]})
c.post(job, data={'csrf_token': t2, 'consent': '1', 'cv': (BytesIO(b'Olive Online\nolive@example.test\nServer 2020-2024'), 'cv.txt')}, content_type='multipart/form-data')
with app.SessionFactory() as db:
    olive = db.scalars(select(ws.PositionCandidate.id).order_by(ws.PositionCandidate.id.desc())).first()
    qs = [q['text'] for q in engine.candidate_application(db, olive).questions]
check('/questions/' not in (receipt(olive).body if receipt(olive) else 'x'), 'online applicant email has no link')
check(any('drive, one way' in q for q in qs), 'online applicant also gets the drive-time question')
olive_link = careers.questions_link.__wrapped__ if hasattr(careers.questions_link, '__wrapped__') else None
with app.app.test_request_context():
    with app.SessionFactory() as db:
        olive_url = careers.questions_link(db.get(ws.Position, pid), db.get(ws.PositionCandidate, olive))
check(cand.get(path(olive_url)).status_code == 404, 'the link never opens an online applicant')

# --- 4. candidates uploaded earlier: invite page --------------------------------------------------------
ben = upload('Ben Upload', 'ben@example.test')
cara = upload('Cara Upload', 'cara@example.test')
page = staff.get(f'/selection/posizioni/{pid}/domande-brevi').get_data(as_text=True)
check('Ben Upload'.split()[0] in page and 'Cara' in page, 'invite page lists uploaded candidates who have not answered')
check('Ann' not in page.split('<table>')[-1] if '<table>' in page else False, 'candidate who already answered is not listed')
check('Olive' not in page, 'online applicant is not listed')
check('private link for each candidate' in page, 'page shows a preview of the email')
staff.post(f'/selection/posizioni/{pid}/domande-brevi', data={'csrf_token': 'csrf-x'})
with app.SessionFactory() as db:
    inv = db.scalars(select(es.EmailRequest).where(es.EmailRequest.event.like(cv_received.INVITE_EVENT + '%'))).all()
check(len(inv) == 2 and all('/selection/questions/' in x.body for x in inv), 'Send queues one invite with a link each')
staff.post(f'/selection/posizioni/{pid}/domande-brevi', data={'csrf_token': 'csrf-x'})
with app.SessionFactory() as db:
    inv2 = db.scalars(select(es.EmailRequest).where(es.EmailRequest.event.like(cv_received.INVITE_EVENT + '%'))).all()
check(len(inv2) == 2, 'pressing Send again sends nothing twice')
board = staff.get(f'/selection/posizioni/{pid}?tab=candidature').get_data(as_text=True)
check('domande-brevi' in board, 'the candidates page has the button')

# --- 5. answers restart the screening for that candidate only ------------------------------------------
with app.SessionFactory() as db:
    pos = db.get(ws.Position, pid)
    run = ir.prepare(db, pos, type('A', (), {'name': 'Pino'})()); run['state'] = 'COMPLETED'
    ctx = position_settings.context(pos); ctx['pdl_filter_run'] = run
    pos.organization_context_json = json.dumps(ctx); db.commit()
    before = run['cv_hashes'][str(cara)]
cara_url = None
with app.app.test_request_context():
    with app.SessionFactory() as db:
        cara_url = careers.questions_link(db.get(ws.Position, pid), db.get(ws.PositionCandidate, cara))
cara_url = path(cara_url)
cc = app.app.test_client(); pg = cc.get(cara_url).get_data(as_text=True)
t3 = re.search(r'name="csrf_token" value="([^"]+)"', pg).group(1)
cc.post(cara_url, data={'csrf_token': t3, 'index': 1, 'answer': '15 minutes', 'action': 'next'})
cc.post(cara_url, data={'csrf_token': t3, 'action': 'submit'})
with app.SessionFactory() as db:
    run = position_settings.context(db.get(ws.Position, pid))['pdl_filter_run']
check(run['by'] == 'Candidate answers' and run['cv_hashes'][str(cara)] != before, 'sending answers restarts the screening with the answers')

# --- 6. "not asked yet" ------------------------------------------------------------------------------------
RULES = [{'id': 1, 'title': 'Experience', 'section': 'priorities', 'need': 'n', 'instruction': 'i', 'scope': 'general', 'overrides_rule_id': None},
         {'id': 2, 'title': 'Drive time', 'section': 'priorities', 'need': 'n', 'scope': 'general', 'overrides_rule_id': None,
          'instruction': 'Leggi il CV e le risposte del candidato. Applica questa priorità soltanto dopo aver ricevuto la risposta sul tempo. Prima della risposta, esprimi DA_CHIARIRE.'}]
def ai(awaiting):
    return lambda prompt: {'priority': 'MEDIUM', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'MEDIA', 'reason': 'r', 'quotes': ['Server, Trattoria Esempio']},
        {'id': 2, 'outcome': 'DA_CHIARIRE', 'reason': 'No drive time given.', 'quotes': [], 'awaiting_answer': awaiting}]}
CV = 'Ben Upload\nServer, Trattoria Esempio, Orlando, FL | 2021 - 2024'
rule_ai.provider_label = lambda: 'test'
rule_ai.generate = ai(True)
r = cr.evaluate(RULES, CV, 'SERVER')
check(r['status'] == 'In linea' and not r['unknown'], 'never asked: candidate is not put on To clarify')
check(r['details'][1]['awaiting_answers'] and r['details'][1]['reason'].startswith('Not asked yet'), 'rule shows Not asked yet')
check(r['qualitative_priority'] == 'Media', 'judged on the rules that can be answered')
check('Not asked yet (waiting for the candidate\'s answers): Drive time' in candidate_review.conclusions(r), 'recruiter summary says what was not asked yet')
r = cr.evaluate(RULES, CV + '\n\n' + cr.ANSWERS_HEADING + '\nQ: drive?\nA: not sure', 'SERVER')
check(r['status'] == 'Da chiarire' and not r['details'][1].get('awaiting_answers'), 'asked but unclear answer: still To clarify')
rule_ai.generate = ai(False)
r = cr.evaluate(RULES, CV, 'SERVER')
check(r['status'] == 'Da chiarire', 'unclear for another reason: still To clarify')
def ai_all_waiting(prompt):
    return {'priority': 'UNCLEAR', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'DA_CHIARIRE', 'reason': 'No dates.', 'quotes': [], 'awaiting_answer': True},
        {'id': 2, 'outcome': 'DA_CHIARIRE', 'reason': 'No drive time.', 'quotes': [], 'awaiting_answer': True}]}
rule_ai.generate = ai_all_waiting
r = cr.evaluate(RULES, CV, 'SERVER')
check(r['status'] == 'Da chiarire' and not r['details'][0].get('awaiting_answers') and r['details'][1].get('awaiting_answers'),
      'AI wrongly says "waiting" on an experience rule: only the rule that waits for an answer is Not asked yet')
EXP3 = dict(RULES[0], id=3, instruction='Read the CV and any application answers and follow these steps.')
check(not cr.waits_for_answer(EXP3) and cr.waits_for_answer(RULES[1]) and not cr.waits_for_answer(RULES[0]),
      'rule text decides which rules can wait for an answer (his drive-time rule yes, experience rules no)')

print(); print(f'FAILURES {fails}')
raise SystemExit(1 if fails else 0)
