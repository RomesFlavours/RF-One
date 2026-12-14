"""Run: PYTHONPATH="<AWSSelection>/RF-One Data Store;<AWSSelection>/Selection" python test_drive_time.py (SQLite in memory, no AWS, no AI).

The drive-time rule needs the candidate's own answer: the online application asks it,
and the CV screening reads the answers together with the résumé.
"""
import os
os.environ.setdefault('RFONE_SELECTION_RULE_AI_PROVIDER', 'openai')
os.environ.setdefault('RFONE_SELECTION_OPENAI_MODEL', 'test-model')
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from rfone_data_store import models as m
from rfone_data_store.models import Base
from rfone_data_store.selection import workspace_models as ps
from workspace import careers, incremental_rules as ir, rule_ai, conversational_rules as cr

failures = []
def check(name, ok):
    print(('PASS ' if ok else 'FAIL ') + name)
    if not ok:
        failures.append(name)

eng = create_engine('sqlite://'); Base.metadata.create_all(eng); db = sessionmaker(eng)()
QS = ["Are you looking for full-time or part-time work?", "Are you available to work weekends?"]
pos = ps.Position(id=14, title='Server', role_code='SERVER', location_label='Mount Dora', timezone='America/New_York',
    status=ps.OPEN, manager_account_id=1, created_by_account_id=1, requirement_set_id=1,
    questions_json='[]', approved_questions_json=__import__('json').dumps(QS))
db.add(pos); db.flush()

# --- the question -----------------------------------------------------------
qs = careers.interview_questions(pos)
check('approved questions kept, in order', [q['text'] for q in qs[:2]] == QS)
check('drive-time question added at the end', qs[-1]['text'] == 'About how many minutes is your drive, one way, from where you live to our Mount Dora restaurant?')
check('added as a standard question', qs[-1]['source'] == 'STANDARD')
pos2 = ps.Position(id=15, title='Host', role_code='HOST', location_label='Winter Park', timezone='America/New_York',
    status=ps.OPEN, manager_account_id=1, created_by_account_id=1, requirement_set_id=1, questions_json='[]',
    approved_questions_json='["How long is your commute to Winter Park?"]')
check('not added twice when the job already asks it', len(careers.interview_questions(pos2)) == 1)

# --- the screening reads the answers ----------------------------------------
CV = "Server at Olive Garden, Orlando. January 2019 to Present."
db.add(m.RawResume(id=1, source_type='UPLOAD', raw_text=CV)); db.add(m.Candidate(id=1, raw_resume_id=1)); db.flush()
online = ps.PositionCandidate(id=100, position_id=14, application_id=1, candidate_id=1, channel=ps.PUBLIC_LINK)
manual = ps.PositionCandidate(id=101, position_id=14, application_id=2, candidate_id=1, channel=ps.MANUAL_UPLOAD)
db.add_all([online, manual]); db.flush()
app = ps.CandidateApplication(position_candidate_id=100, questions_json=__import__('json').dumps(qs), status=ps.A_SUBMITTED)
db.add(app); db.flush()
db.add(ps.Answer(candidate_application_id=app.id, question_index=0, question_text=QS[0], question_source='STANDARD', answer_text='Full-time'))
db.add(ps.Answer(candidate_application_id=app.id, question_index=2, question_text=qs[-1]['text'], question_source='STANDARD', answer_text='About 20 minutes'))
db.flush()

text_online, h_online = ir.cv_input(db, online)
text_manual, h_manual = ir.cv_input(db, manual)
check('online applicant: screening reads CV + answers', text_online.startswith(CV) and 'A: About 20 minutes' in text_online and ir.ANSWERS_HEADING in text_online)
check('answers keep their question', 'Q: About how many minutes is your drive' in text_online)
check('manual upload: CV only, unchanged', text_manual == CV)
check('new answers make the candidate be read again', h_online != h_manual)

# --- end to end with a fake AI: the drive-time quote comes from the answers ---
RULES = [{'id': 2, 'title': 'Drive time', 'section': 'priorities', 'need': 'n', 'instruction': 'i', 'scope': 'general', 'overrides_rule_id': None}]
seen = []
def ai(prompt):
    seen.append(prompt)
    return {'priority': 'HIGH', 'reason': 'Short drive.', 'rules': [{'id': 2, 'outcome': 'ALTA', 'reason': '20 minutes, within 30.', 'quotes': ['About 20 minutes']}]}
rule_ai.generate = ai; rule_ai.provider_label = lambda: 'test'
r = cr.evaluate(RULES, text_online, 'SERVER')
check('AI is given the answers', 'About 20 minutes' in seen[0])
check('drive-time rule decided from the answer (not To clarify)', r['details'][0]['ai_outcome'] == 'ALTA' and r['status'] == 'In linea')
check('the answer is accepted as evidence', r['details'][0]['quotes'] == ['About 20 minutes'])

print()
print('ALL PASS' if not failures else f'{len(failures)} FAILED: {failures}')
raise SystemExit(1 if failures else 0)
