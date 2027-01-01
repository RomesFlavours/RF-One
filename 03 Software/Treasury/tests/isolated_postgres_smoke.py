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
with db.begin() as session:
 session.execute(text("""
 CREATE TABLE rfone_account_domain_access(account_id int,domain_code text,enabled boolean,scope text);
 CREATE TABLE legal_entities(id int, legal_name text,status text);
 CREATE TABLE restaurants(id int,legal_entity_id int,default_currency text);
 CREATE TABLE tip_payment_cycles(id int, restaurant_id int,period_start timestamp,period_end timestamp,status text);
 CREATE TABLE tip_payment_instructions(id int,payment_cycle_id int,employee_id int,amount_minor int,status text,provider text,provider_transaction_id text,idempotency_key text);
 CREATE TABLE approved_compensation_snapshots(id int,legal_entity_id int,period_start timestamp,period_end timestamp);
 CREATE TABLE approved_employee_compensation_results(snapshot_id int,gross_pay numeric,tips_amount numeric);
 CREATE TABLE compensation_reconciliations(snapshot_id int);
 CREATE TABLE compensation_export_confirmations(snapshot_id int);
 INSERT INTO legal_entities VALUES(1,'WP','ACTIVE'),(2,'MD','ACTIVE');
 INSERT INTO restaurants VALUES(10,1,'USD'),(20,2,'USD');
 INSERT INTO tip_payment_cycles VALUES (1,10,now(),now(),'OPEN'),(2,20,now(),now(),'OPEN');
 INSERT INTO tip_payment_instructions VALUES (1,1,33,1234,'READY'),(2,2,33,888,'READY'),(3,2,44,400,'SENT');
 INSERT INTO approved_compensation_snapshots VALUES (1,2,now(),now()),(2,1,now(),now());
 INSERT INTO approved_employee_compensation_results VALUES(1,200,30),(1,130,10),(2,400,0);
 INSERT INTO compensation_export_confirmations VALUES (2);
 """))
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
who=1
def send(module,ref,status):
 post('/treasury/requests',dict(source_module=module,source_id=str(ref),csrf_token='test',amount='99999',payer_company_id='wrong'),status)
send("TIPS",1,403)
with db.begin() as session:
 session.execute(text("""INSERT INTO rfone_account_domain_access
 SELECT a,d,true,'ALL' FROM generate_series(1,2) a CROSS JOIN unnest(ARRAY['COMPENSATION','TIPS']) d"""))
page=client.get('/treasury')
assert b'Instruction #1' in page.data and b'Instruction #3' not in page.data and b'Snapshot #1' in page.data
send('TIPS',3,409)
send('COMPENSATION',2,409)
for domain,ref,value,company in [('TIPS',1,'12.34',1),('COMPENSATION',1,'330.00',2),('TIPS',2,'8.88',2)]:
 who=1
 send(domain,ref,302)
 send(domain,ref,409)
 with db.begin() as session:
  rec=session.execute(text('select * from treasury_payment_requests where source_module=:d and source_reference=:r'),dict(d=domain,r=str(ref))).mappings().one()
  assert rec.amount==__import__('decimal').Decimal(value) and rec.payer_company_id=='LE:'+str(company)
  if ref==2: session.execute(text("update tip_payment_instructions set status='SENT' where id=2"))
 who=2
 url='/treasury/requests/'+str(rec.id)
 post(url+'/decision',decision,409 if ref==2 else 302)
 post(url+'/sandbox',decision,409)
 print('RF OK',domain,ref,value,company)
assert client.get('/treasury').status_code==200
