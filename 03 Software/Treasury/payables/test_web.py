import os,sys
assert os.getenv("RFONE_STAGING_DB_HOST")=="pg" and not os.getenv("RFONE_DATABASE_URL")
from types import SimpleNamespace as N
from flask import Flask,abort,request
from sqlalchemy import create_engine,text
from sqlalchemy.orm import sessionmaker
from treasury_routes import register_treasury_routes
import payables as ap
from unittest.mock import patch
from werkzeug.datastructures import MultiDict
db=sessionmaker(bind=create_engine("postgresql+psycopg2://postgres@pg/postgres"))
app=Flask(__name__)
app.testing=True
app.jinja_env.globals['csrf_token']=lambda:'test'
user=N(id=7,is_admin=True,is_owner=True,username='test',status='ACTIVE')
os.environ.update(RFONE_STAGING_BANK_ALLOWED='test',RFONE_STAGING_PURCHASING_ALLOWED='test')
def csrf():
 if request.form.get('csrf_token')!='test':abort(403)
register_treasury_routes(app,SessionFactory=db,require_login=lambda f:f,load_current_account=lambda s:user,require_csrf=csrf)
client=app.test_client()
url='/treasury?ap=1&demo=1'
def post(op,status=302,**kw):
 r=client.post(url,data=dict(csrf_token='test',op=op,**kw))
 assert r.status_code==status,(op,r.status_code)
def state():
 with db() as s:return s.scalar(text("select payload from rf_ap_stage where mode='demo-7'"))
assert client.post(url).status_code==403
user.is_owner=False
assert client.get(url).status_code==403
user.is_owner=True
assert client.get(url).status_code==200
for site in ['WP','MD']:
 def auth(n,amt,status=302):
  uid=site+'-'+str(n)
  post('authorize',status,inv=uid,day=str(ap.today()),**{'amt_'+uid:amt,'ver_'+uid:'1'})
 auth(3,'10',409)
 post('verify',uid=site+'-3')
 auth(3,'10')
 auth(4,'10',409)
 auth(5,'10',409)
 auth(6,'10',409)
 auth(7,'51',409)
 auth(8,'10',409)
 post('match',uid=site+'-8',movement='TEST-'+site+'-8',reason='fixture')
 auth(8,'10',409)
 post('suspend',uid=site+'-1',reason='review')
 auth(1,'1',409)
 post('resume',uid=site+'-1')
 print('RF',site,'forecast verification partial paid card ambiguity debit hold OK')
ids=[site+'-'+str(i) for site in ['WP','MD'] for i in [1,2]]
data=dict(inv=ids,day=str(ap.today()))
for uid in ids:data.update({'amt_'+uid:'40.00','ver_'+uid:'1'})
post('authorize',**data)
post('authorize',409,**data)
assert client.get(url).status_code==200
groups=[o for o in state()['orders'] if len(o['parts'])==2]
assert len(groups)==2 and {o['entity'] for o in groups}=={'WP','MD'}
for o in groups:
 assert o['total']==8000
 post('post_test',order=o['id'])
 post('post_test',409,order=o['id'])
assert client.get(url).status_code==200
assert sum(o['status']=='RECONCILED' for o in state()['orders'])==2
print('RF 2 batches / 4 invoices reconciled, duplicate blocked')
with patch.object(ap,'load',return_value=([],[],__import__('time').time())):
 assert client.get('/treasury?ap=1').status_code==200
with patch.object(ap,'load',side_effect=ValueError()):
 assert client.get('/treasury?ap=1').status_code==503
print('RF isolated modes, permissions and stale source checks OK')
for v in ['bank','purchasing']:
 r=client.get(url+'&view='+v)
 assert r.status_code==200 and b'WP-1' in r.data and b'MD-1' in r.data
 assert client.post(url+'&view='+v,data=dict(csrf_token='test')).status_code==400
 print('RF',v,'return view WP MD OK')
