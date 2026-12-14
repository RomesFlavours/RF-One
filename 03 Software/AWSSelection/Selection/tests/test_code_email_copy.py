# Run: python test_code_email_copy.py "<AWSSelection>/Selection"  (throwaway SQLite, fake people, nothing sent)
"""The sign-in code from the Aruba page is also emailed from rfone@romesflavours.com, so it reaches the inbox
when Gmail files the rmaed.it copy as spam. The Aruba flow itself is unchanged."""
import os, sys, tempfile, json, time, hmac, hashlib, secrets
SEL = sys.argv[1]
TMP = tempfile.mkdtemp(prefix='codecopy_')
KEY = 'k' * 64
os.environ.update(RFONE_DATABASE_URL='sqlite:///' + (TMP + '/t.db').replace(os.sep, '/'), RFONE_SELECTION_UPLOAD_DIR=TMP + '/up',
                  RFONE_SELECTION_REQUIRE_RFONE_LOGIN='1', RFONE_WEB_BASE_URL='https://rfone.example.test',
                  RFONE_FLASK_SECRET_KEY='codecopy-check', RFONE_SELECTION_ARUBA_KEY=KEY,
                  RFONE_SELECTION_RULE_AI_PROVIDER='openai', RFONE_SELECTION_OPENAI_MODEL='test-model',
                  RFONE_SELECTION_OPENAI_API_KEY='test-dummy-no-calls')
for k in ('RFONE_SELECTION_DOCUMENT_BUCKET', 'RFONE_PUBLIC_BASE_URL', 'RFONE_SELECTION_AI', 'RFONE_SELECTION_AI_CV',
          'RFONE_SMS_ORIGINATION_IDENTITY', 'RFONE_SELECTION_CODE_EMAIL_COPY'):
    os.environ.pop(k, None)
os.chdir(SEL); sys.path[:0] = [SEL, os.path.join(os.path.dirname(SEL), 'RF-One Data Store')]
import app
from rfone_data_store import models as m
from workspace import careers, aruba_bridge
m.Base.metadata.create_all(app._engine)
sent = []
fails = 0
def check(cond, msg):
    global fails
    print(('PASS ' if cond else 'FAIL ') + msg); fails += 0 if cond else 1

with app.app.test_request_context():
    STATE = aruba_bridge.serializer().dumps({'nonce': secrets.token_urlsafe(32), 'job': None})
client = app.app.test_client()

def relay(payload):
    body = json.dumps(payload).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(KEY.encode(), stamp.encode() + b'\n' + body, hashlib.sha256).hexdigest()
    return client.post('/selection/candidate/bridge/relay', data=body, content_type='application/json',
                       headers={'X-RFOne-Time': stamp, 'X-RFOne-Signature': sig})

def wait_for(n):
    for _ in range(50):
        if len(sent) >= n: return
        time.sleep(0.05)

careers.deliver_code = lambda **k: sent.append(k)
r = relay({'action': 'code', 'full_name': 'Test Candidate', 'email': 'test.candidate@example.test', 'state': STATE, 'ip': '1.2.3.4'})
data = r.get_json() or {}
wait_for(1)
check(r.status_code == 200 and data.get('ok') and len(data.get('delivery_code', '')) == 6,
      'Aruba still gets the code back to send its own email, as before')
check(len(sent) == 1 and sent[0]['to_address'] == 'test.candidate@example.test' and sent[0]['code'] == data.get('delivery_code'),
      'the same code is also emailed to the candidate from the RF-One sender')
check(sent and sent[0]['full_name'] == 'Test Candidate', 'the copy greets the candidate by name')
check(data.get('email_sent') is True, 'Aruba is told the code already went out (so it can skip the rmaed.it email)')

def boom(**k):
    sent.append('tried'); raise careers.DeliveryNotAvailable('smtp down')
careers.deliver_code = boom
time.sleep(61)  # the 60-second resend cooldown
r = relay({'action': 'code', 'full_name': 'Test Candidate', 'email': 'test.candidate@example.test', 'state': STATE, 'ip': '1.2.3.4'})
wait_for(2)
check((r.get_json() or {}).get('email_sent') is False, 'when the RF-One email fails, Aruba is told to send its own')
check(r.status_code == 200 and (r.get_json() or {}).get('ok') and sent[-1] == 'tried',
      'if the RF-One email fails, the Aruba flow still works (candidate gets the rmaed.it email as before)')

os.environ['RFONE_SELECTION_CODE_EMAIL_COPY'] = '0'
careers.deliver_code = lambda **k: sent.append(k)
before = len(sent)
time.sleep(61)
r = relay({'action': 'code', 'full_name': 'Test Candidate', 'email': 'test.candidate@example.test', 'state': STATE, 'ip': '1.2.3.4'})
time.sleep(0.5)
check(r.status_code == 200 and len(sent) == before and (r.get_json() or {}).get('email_sent') is False,
      'switch RFONE_SELECTION_CODE_EMAIL_COPY=0 turns it off and Aruba sends as before')

def slow(**k):
    time.sleep(12); sent.append('late')
careers.deliver_code = slow
os.environ.pop('RFONE_SELECTION_CODE_EMAIL_COPY')
time.sleep(61)
t0 = time.time()
r = relay({'action': 'code', 'full_name': 'Test Candidate', 'email': 'test.candidate@example.test', 'state': STATE, 'ip': '1.2.3.4'})
check(time.time() - t0 < 11 and (r.get_json() or {}).get('email_sent') is False,
      'a slow mail server never holds the candidate more than 8 seconds; Aruba then sends its own')

print('ALL PASS' if not fails else f'FAILURES {fails}')
sys.exit(1 if fails else 0)
