"""Run: PYTHONPATH="<AWSSelection>/RF-One Data Store;<AWSSelection>/Selection" python test_cv_quotes.py (no AWS, no AI).

CV screening must not throw a whole candidate away because one AI quote differs
from the CV by typography, and must never save a conclusion without evidence.
"""
import os
os.environ.setdefault('RFONE_SELECTION_RULE_AI_PROVIDER', 'openai')
os.environ.setdefault('RFONE_SELECTION_OPENAI_MODEL', 'test-model')
from workspace import evidence, rule_ai, conversational_rules as cr, cv_observations as co

failures = []
def check(name, ok):
    print(('PASS ' if ok else 'FAIL ') + name)
    if not ok:
        failures.append(name)

CV = """JOHN SAMPLE
Server – Olive Garden, Orlando  January 2015 to Present
• I have worked in restaurants for 30 years , 17 of them were fine dining.
Managed a team of 12 in a busy dining-
room. Customer’s needs come first.
Languages: English, Italian"""

# --- evidence.found: typography is ignored, words are not -------------------
check('exact quote', evidence.found('January 2015 to Present', CV))
check('space before comma tidied by the AI', evidence.found('I have worked in restaurants for 30 years, 17 of them were fine dining.', CV))
check('curly apostrophe vs straight', evidence.found("Customer's needs come first", CV))
check('en dash vs hyphen', evidence.found('Server - Olive Garden', CV))
check('hyphenated line break', evidence.found('a busy diningroom', CV) or evidence.found('busy dining-room', CV))
check('quote wrapped in quotation marks', evidence.found('"Languages: English, Italian"', CV))
check('two pieces joined with ...', evidence.found('Server – Olive Garden ... January 2015 to Present', CV))
check('case differences', evidence.found('MANAGED A TEAM OF 12', CV))
check('invented words rejected', not evidence.found('I have worked in restaurants for 40 years', CV))
check('paraphrase rejected', not evidence.found('Worked 30 years in fine dining restaurants', CV))
check('translation rejected', not evidence.found('Ho lavorato nei ristoranti per 30 anni', CV))
check('one invented piece after ... rejected', not evidence.found('January 2015 to Present ... head chef at Nobu', CV))
check('too short rejected', not evidence.found('a', CV))
check('words out of order rejected', not evidence.found('Present to 2015 January', CV))

# --- evaluate: per-rule handling, no whole-candidate failure -----------------
RULES = [
    {'id': 1, 'title': 'Experience', 'section': 'priorities', 'need': 'n', 'instruction': 'i', 'scope': 'general', 'overrides_rule_id': None},
    {'id': 2, 'title': 'Languages', 'section': 'requirements', 'need': 'n', 'instruction': 'i', 'scope': 'general', 'overrides_rule_id': None},
]
calls = []
def fake(answers):
    it = iter(answers)
    def gen(prompt):
        calls.append(prompt)
        return next(it)
    return gen
rule_ai.provider_label = lambda: 'test'

# 1) AI tidies a quote: accepted, no error.
calls.clear()
rule_ai.generate = fake([{'priority': 'MEDIUM', 'reason': 'ok', 'rules': [
    {'id': 1, 'outcome': 'MEDIA', 'reason': 'r', 'quotes': ['I have worked in restaurants for 30 years, 17 of them were fine dining.']},
    {'id': 2, 'outcome': 'IN_LINEA', 'reason': 'r', 'quotes': ['Languages: English, Italian']}]}])
r = cr.evaluate(RULES, CV, 'SERVER')
check('tidied quote: saved with its outcome', r['details'][0]['ai_outcome'] == 'MEDIA' and r['status'] == 'In linea')
check('tidied quote: only one AI call', len(calls) == 1)

# 2) One invented quote: second chance with feedback, then fixed.
calls.clear()
rule_ai.generate = fake([
    {'priority': 'HIGH', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'ALTA', 'reason': 'r', 'quotes': ['Worked at Nobu for 5 years']},
        {'id': 2, 'outcome': 'IN_LINEA', 'reason': 'r', 'quotes': ['Languages: English, Italian']}]},
    {'priority': 'HIGH', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'ALTA', 'reason': 'r2', 'quotes': ['January 2015 to Present']}]}])
r = cr.evaluate(RULES, CV, 'SERVER')
check('retry: second call only for the bad rule', len(calls) == 2 and 'quotes_not_found_in_CV' in calls[1] and 'Worked at Nobu' in calls[1])
check('retry: fixed rule keeps its conclusion', r['details'][0]['ai_outcome'] == 'ALTA' and r['details'][0]['quotes'] == ['January 2015 to Present'])
check('retry: other rule untouched', r['details'][1]['ai_outcome'] == 'IN_LINEA')

# 3) Still no real evidence after the retry: that rule becomes To clarify, candidate saved.
calls.clear()
rule_ai.generate = fake([
    {'priority': 'HIGH', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'ALTA', 'reason': 'r', 'quotes': ['Worked at Nobu for 5 years']},
        {'id': 2, 'outcome': 'NON_IN_LINEA', 'reason': 'r', 'quotes': ['Speaks only French']}]},
    {'priority': 'HIGH', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'ALTA', 'reason': 'r', 'quotes': ['Head waiter at Nobu']},
        {'id': 2, 'outcome': 'NON_IN_LINEA', 'reason': 'r', 'quotes': ['French only']}]}])
r = cr.evaluate(RULES, CV, 'SERVER')
check('no evidence: no error, candidate saved', r['status'] == 'Da chiarire')
check('no evidence: rules downgraded to To clarify', [d['ai_outcome'] for d in r['details']] == ['DA_CHIARIRE', 'DA_CHIARIRE'])
check('no evidence: not marked UnFit without evidence', not r['unfit'])
check('no evidence: invented quotes never saved', all(d['quotes'] == [] for d in r['details']))
check('no evidence: recruiter sees why', all(cr.UNVERIFIED_NOTE in d['reason'] for d in r['details']))
check('no evidence: HIGH priority dropped', r['qualitative_priority'] == 'Da chiarire')

# 4) Retry call fails: the first answer is still saved, downgraded.
calls.clear()
def boom_after_first():
    first = {'priority': 'MEDIUM', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'MEDIA', 'reason': 'r', 'quotes': ['made up']},
        {'id': 2, 'outcome': 'IN_LINEA', 'reason': 'r', 'quotes': ['Languages: English, Italian']}]}
    state = {'n': 0}
    def gen(prompt):
        state['n'] += 1
        if state['n'] == 1:
            return first
        raise RuntimeError('Risposta OpenAI incompleta o non valida. Nessun risultato sostitutivo generato.')
    return gen
rule_ai.generate = boom_after_first()
r = cr.evaluate(RULES, CV, 'SERVER')
check('retry failure: candidate still saved', r['details'][0]['ai_outcome'] == 'DA_CHIARIRE' and r['details'][1]['ai_outcome'] == 'IN_LINEA')

# 5) Overall reason too long: shortened, not an error.
rule_ai.generate = fake([{'priority': 'MEDIUM', 'reason': 'word ' * 200, 'rules': [
    {'id': 1, 'outcome': 'MEDIA', 'reason': 'r', 'quotes': ['January 2015 to Present']},
    {'id': 2, 'outcome': 'IN_LINEA', 'reason': 'r', 'quotes': ['Languages: English, Italian']}]}])
r = cr.evaluate(RULES, CV, 'SERVER')
check('long reason shortened', len(r['reason']) <= 450)

# 6) Conclusion with no quote at all, and none on retry: To clarify.
rule_ai.generate = fake([
    {'priority': 'MEDIUM', 'reason': 'ok', 'rules': [
        {'id': 1, 'outcome': 'MEDIA', 'reason': 'r', 'quotes': []},
        {'id': 2, 'outcome': 'IN_LINEA', 'reason': 'r', 'quotes': ['Languages: English, Italian']}]}])
r = cr.evaluate(RULES, CV, 'SERVER')
check('conclusion without any quote: To clarify', r['details'][0]['ai_outcome'] == 'DA_CHIARIRE')

# 7) Structural problems still fail (and the worker retries them once).
rule_ai.generate = fake([{'priority': 'MEDIUM', 'reason': 'ok', 'rules': [
    {'id': 1, 'outcome': 'MEDIA', 'reason': 'r', 'quotes': ['January 2015 to Present']}]}])
try:
    cr.evaluate(RULES, CV, 'SERVER'); check('missing rule still an error', False)
except ValueError:
    check('missing rule still an error', True)
check('AI check failures are retried', cr.retryable('Esito AI non valido.') and cr.retryable('Risposta di valutazione AI non valida; riprova.'))
check('wrong key is not retried', not cr.retryable('Credenziale OpenAI non valida.'))
check('changed CV is not retried', not cr.retryable('Il CV o il ruolo è cambiato durante la lettura. Premi Applica Filtri e Regole per aggiornarlo.'))

# --- summary: one bad quote no longer loses the whole summary -----------------
def section(key, quotes, uncertain=False, n=1):
    return {'key': key, 'bullets': [{'text': 'point', 'quotes': quotes, 'uncertain': uncertain}] * n}
raw = {'sections': [section('profile', ['January 2015 to Present']),
    section('strengths', ['Worked at Nobu']),
    section('limits', ['Customer’s needs come first'.replace('’', "'")]),
    section('clarifications', [], True),
    section('conclusion', ['Languages: English, Italian'], n=8)]}
s = co.validate(raw, CV)
check('summary saved despite one invented quote', len(s) == 5)
check('summary: point without evidence becomes to verify', s[1]['bullets'][0]['uncertain'] is True and s[1]['bullets'][0]['quotes'] == [])
check('summary: good points kept as documented', s[0]['bullets'][0]['uncertain'] is False and s[2]['bullets'][0]['quotes'])
check('summary: more than six points trimmed', len(s[4]['bullets']) == 6)

print()
print('ALL PASS' if not failures else f'{len(failures)} FAILED: {failures}')
raise SystemExit(1 if failures else 0)
