"""Run inside the staging web image on an isolated Docker network with a disposable PostgreSQL host pg. No provider traffic."""
import os
if os.environ.get('RFONE_STAGING_DB_HOST') != 'pg' or os.environ.get('RFONE_DATABASE_URL'):
    raise RuntimeError('Disposable pg only')
for name in ('MERCURY_SANDBOX_ACCOUNT_WP','MERCURY_SANDBOX_ACCOUNT_MD','MERCURY_SANDBOX_API_TOKEN','MERCURY_SANDBOX_TOKEN'):
    os.environ.pop(name,None)
import os,uuid
from types import SimpleNamespace as N
from flask import Flask,abort,request
from sqlalchemy import create_engine,text
from sqlalchemy.orm import sessionmaker
from unittest.mock import patch
from treasury_routes import register_treasury_routes
import requests
db=sessionmaker(bind=create_engine("postgresql+psycopg2://postgres@pg/postgres"))
app=Flask(__name__)
app.testing=True
app.jinja_env.globals['csrf_token']=lambda:'test'
def csrf():
 if request.form.get('csrf_token')!='test':abort(403)
def user(_):
 return N(id=who,status='ACTIVE',is_admin=who==1,is_owner=who==2)
register_treasury_routes(app,SessionFactory=db,require_login=lambda f:f,load_current_account=user,require_csrf=csrf)
client=app.test_client()
who=3
assert client.get('/treasury').status_code==403
for company in ('WP','MD'):
 who=1
 assert client.get('/treasury').status_code==200
 path='/treasury/requests'
 data=dict(source_module='MANUAL',source_reference='demo',amount='1.01',payer_company_id=company,beneficiary_reference=str(uuid.uuid4()),purpose='test')
 def post(p,d,expected):
  r=client.post(p,data=d)
  assert r.status_code==expected,(p,r.status_code,expected)
 post(path,data,403)
 data['csrf_token']='test'
 post(path,data,302)
 post(path,data,302)
 post(path,dict(data,amount='2.01'),409)
 with db() as session:
  pid=str(session.execute(text('select id from treasury_payment_requests where payer_company_id=:c'),{'c':company}).scalar_one())
 url=path+'/'+pid
 decision=dict(csrf_token='test',decision='APPROVE')
 post(url+'/decision',decision,403)
 who=2
 post(url+'/decision',decision,302)
 post(url+'/decision',decision,409)
 post(url+'/sandbox',decision,503)
 os.environ['MERCURY_SANDBOX_ACCOUNT_'+company]=str(uuid.uuid4())
 os.environ['MERCURY_SANDBOX_API_TOKEN']='dummy'
 with patch('requests.post') as send:
  if company=='WP':
   send.return_value=N(status_code=200,json=lambda:dict(id=str(uuid.uuid4()),status='pending'))
  else:send.side_effect=requests.Timeout()
  post(url+'/sandbox',decision,302)
  post(url+'/sandbox',decision,409)
  assert send.call_count==1
  assert send.call_args.args[0].startswith('https://api-sandbox.mercury.com/')
  assert send.call_args.kwargs['json']['idempotencyKey']==pid
 with db() as session:
  events=session.execute(text('select to_status from treasury_payment_events where request_id=:id order by occurred_at'),{'id':pid}).scalars().all()
  assert events==['PENDING_APPROVAL','APPROVED','EXECUTING','SUBMITTED' if company=='WP' else 'REVIEW_REQUIRED'],events
 print('MERC isolated',company,events)
