import os,re,secrets
from types import SimpleNamespace
from flask import Flask,abort
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from cryptography.fernet import Fernet
os.environ['RFONE_STAGING_MODE']='test'
import payroll_invitation as inv
from unittest.mock import patch
from contextlib import ExitStack
def run():
    engine=sa.create_engine('sqlite://')
    factory=sessionmaker(bind=engine)
    person=SimpleNamespace(active=True,email='demo@example.invalid')
    actor=SimpleNamespace(id=11)
    app=Flask("payroll_invitation")
    app.secret_key=secrets.token_bytes()
    app.testing=True
    app.jinja_env.globals.update(csrf_token=lambda:'sample')
    app.add_url_rule('/admin/<int:employee_id>','registry_banking',lambda employee_id:'')
    inv.register(app,factory,lambda fn:fn,lambda db,eid:(actor,person),lambda:None)
    client=app.test_client()
    admin='/admin/roles/employees/123/payroll-request'
    url='/payroll/complete'
    with ExitStack() as stack:
        def mock(obj,name,**kwargs):
            return stack.enter_context(patch.object(obj,name,**kwargs))
        mock(inv.directory,'resolve_employee_id',return_value=123)
        mock(inv.directory,'_event')
        mock(sa.orm.Session,'scalar',return_value=person)
        mail=mock(inv.account_email,'send_email')
        os.environ[inv.bank.KEY_ENV]=Fernet.generate_key().decode()
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE '+'registry_payroll'+' (employee_id BIGINT PRIMARY KEY,payload BYTEA NOT NULL)'))
        def issue():
            r=client.post(admin,data=dict(recipient=person.email))
            assert r.status_code==200
            return re.search(r'complete#([A-Za-z0-9_-]{43})',r.text)[1]
        def submit(k,**fields):
            return client.post(url,data=dict(ticket=k,**fields),content_type='multipart/form-data')
        assert client.get(url).status_code==200
        old=issue()
        k=issue()
        assert submit(old).status_code==410
        assert submit(k,action='open').status_code==200
        assert submit(k).status_code==422
        data=dict(street='1 Test',city='Test',state='FL',zip_code='00000',ssn='000001234',id_number='TEST1234')
        assert 'was saved' in submit(k,**data).text
        assert submit(k,**data).status_code==410
        with factory() as db:
            assert inv.payroll.read(db,123)==data
        k=issue()
        person.active=False
        assert submit(k).status_code==410
        person.active=True
        person.email='other@example.invalid'
        assert submit(k).status_code==410
        person.email='demo@example.invalid'
        with patch.object(inv.time,'time',return_value=9999999999):
            assert submit(k).status_code==410
        mail.assert_not_called()
        inv.STAGE=False
        os.environ['RFONE_EMAIL_FROM_ADDRESS']='test@example.invalid'
        assert client.post(admin,data=dict(recipient=person.email)).status_code==302
        assert mail.call_count==1 and mail.call_args.kwargs['to_address']==person.email
        print('INVITE_TESTS_OK')
run()