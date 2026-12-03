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
print('OK 3/3')
