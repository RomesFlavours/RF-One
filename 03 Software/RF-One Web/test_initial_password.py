"""Standalone: the temporary Training password setting. Values here are test values."""
import os
import training_integration as ti
os.environ.pop('TRAINING_INITIAL_PASSWORD', None)
assert ti.generate_initial_password() != ti.generate_initial_password()
os.environ['TRAINING_INITIAL_PASSWORD'] = 'TestValue99'
assert ti.generate_initial_password() == ti.generate_initial_password() == 'TestValue99'
os.environ['TRAINING_INITIAL_PASSWORD'] = 'short'
try: ti.generate_initial_password()
except ValueError: pass
else: raise AssertionError('short value accepted')
# Never-activated login: the link stays mandatory even when it gets access beyond Training.
import training_account_routes as tar
from types import SimpleNamespace as N
ti.get_link_for_rfone_account = lambda db, i: N(training_account_id=1)
ti.is_pure_training_student = lambda db, a: False  # extra access added before activation
prof = N(must_change_password=True)
db = N(get=lambda *a: prof)
acc = lambda **k: N(**dict(dict(id=1, email_verified_at=None, status='ACTIVE', is_admin=False, is_owner=False), **k))
assert tar.pending_link_activation(db, acc())
assert not tar.pending_link_activation(db, acc(email_verified_at=1))
assert not tar.pending_link_activation(db, acc(is_admin=True))
import training_activation_guard as g
from flask import Flask
from contextlib import nullcontext
out = []
app = Flask(__name__); app.secret_key = 'test'
def blocked(account):
    out.clear()
    with app.test_request_context('/'):
        return g.reject_pending_session(app, lambda: nullcontext(db), N(load_current_account=lambda d: account, log_out=lambda: out.append(1))) is not None and out == [1]
assert blocked(acc()) and not blocked(acc(email_verified_at=1))
prof.must_change_password = False
assert not blocked(acc()) and not tar.pending_link_activation(db, acc())
print('OK 8/8')
