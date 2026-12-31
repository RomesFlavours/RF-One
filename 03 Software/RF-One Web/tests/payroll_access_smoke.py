import os,secrets
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from types import SimpleNamespace
from unittest.mock import patch
from flask import Flask,abort,request
from cryptography.fernet import Fernet
from io import BytesIO
from werkzeug.datastructures import FileStorage
os.environ['RFONE_STAGING_MODE']='management'
import payroll_access as a
os.environ[a.bank.KEY_ENV]=Fernet.generate_key().decode()
engine=sa.create_engine('sqlite://')
factory=sessionmaker(bind=engine)
owner=SimpleNamespace(id=1,status='ACTIVE',is_admin=True,is_owner=True)
delegate=SimpleNamespace(id=2,status='ACTIVE',is_admin=True,is_owner=False)
employee=SimpleNamespace(id=3,active=True,display_name='Sample')
actor=owner
app=Flask('payroll_access')
app.testing=True
app.secret_key=secrets.token_bytes()
app.add_url_rule('/employee/<int:employee_id>','registry_banking',lambda employee_id:'')
app.jinja_env.globals['csrf_token']=lambda:'test'
a.register(app,factory,lambda f:f,lambda db,eid:(actor,employee),lambda: None if request.form.get('csrf_token')=='test' else abort(400))
client=app.test_client()
def post(action,eid=3):
    return client.post('/admin/roles/employees/%d/payroll-access'%eid,data=dict(operation=action,csrf_token='test'))
with patch.object(a.directory,'_event') as event,patch.object(a.bank,'_record',return_value=None):
    raw=b'%PDF-1.4 demo %%EOF'
    with factory() as db:
        db.execute(sa.text('CREATE TABLE registry_payroll (employee_id BIGINT PRIMARY KEY, payload BYTEA NOT NULL)'))
        a.payroll.save(db,3,1,dict(ssn='000001234',id_number='TEST5678',city='Demo'),{k:FileStorage(BytesIO(raw),filename='sample.pdf') for k in a.DOCS})
        db.commit()
    r=post('view')
    assert r.status_code==200 and '000001234' in r.text and 'TEST5678' in r.text and 'no-store' in r.headers['Cache-Control']
    for k in a.DOCS:
        assert post(k).data==raw
    actor=delegate
    assert post('view').status_code==200 and post('ssn_file').data==raw
    assert post('grant').status_code==400 and post('revoke').status_code==400
    actor.is_admin=False
    assert post('view').status_code==403 and post('license_file').status_code==403
    actor.is_admin=True
    actor.status='INACTIVE'
    assert post('view').status_code==403
    actor=owner
    employee.active=False
    assert post('view').status_code==404
    assert client.get('/admin/roles/employees/3/payroll-access').status_code==405
    assert client.post('/admin/roles/employees/3/payroll-access',data={'operation':'view'}).status_code==400
    assert '000001234' not in str(event.call_args_list)
    print('ACCESS_TESTS_OK')