import os,json,sqlite3
from pathlib import Path
root=Path(__file__).resolve().parent
web=root/'app/RF-One Web'
ds=root/'app/RF-One Data Store/rfone_data_store/bank_reconciliation'
db=root/'prova/prima-movimenti/backup.sqlite3'
import tempfile
td=tempfile.TemporaryDirectory(dir=root/'prova/prima-movimenti',ignore_cleanup_errors=True)
bak=Path(td.name)
a=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
c=sqlite3.connect(bak/'test.sqlite3')
a.backup(c)
a.close();c.close()
import sys
sys.path[:0]=[str(web),str(ds.parent.parent)]
os.chdir(web)
os.environ.update(RFONE_DATABASE_URL='sqlite:///'+(bak/'test.sqlite3').as_posix(),RFONE_FLASK_SECRET_KEY='test-only',AWS_EC2_METADATA_DISABLED='true',AWS_CONFIG_FILE=os.devnull,AWS_SHARED_CREDENTIALS_FILE=os.devnull)
from db import SessionFactory
import app,auth,re
from rfone_data_store import models as m
with SessionFactory() as conn:
 user=conn.query(m.RFOneAccount).filter_by(username='demo_bank').one()
 uid,version=user.id,user.session_version
app.app.config.update(TESTING=True,BANK_IMPORT_STAGING_DIR=str(bak/'staging'))
cl=app.app.test_client()
with cl.session_transaction() as ses:
 ses[auth.SESSION_ACCOUNT_KEY]=uid
 ses[auth.SESSION_VERSION_KEY]=version
def page(path='/bank'):
 res=cl.get(path)
 print(path,res.status_code,len(res.data))
 assert res.status_code==200
 return res.get_data(as_text=True)

url='/bank/movimenti'
def load():
 res=cl.get(url+'/data')
 assert res.status_code==200
 return res.get_json()
d=load()
import collections
print(len(d['rows']),collections.Counter(r['state'] for r in d['rows']),collections.Counter(r['locked'] for r in d['rows']))
print({k:len(v) for k,v in d['catalog'].items()})
html=page('/bank/review')
assert 'id="setwho"' in html and 'id="setwhy"' in html and 'id="group"' in html
assert 'Arricchitori' in page('/bank/work')
assert cl.get('/bank/work/arricchitori').location=='/bank/work#arricchitori'
token=re.search('name="csrf" content="([^"]+)"',html)[1]
assert len(d['rows'])==3299
assert sum(r['assigned'] for r in d['rows'])==3234
assert sum(r['reviewed'] for r in d['rows'])==382
assert sum(bool(r['locked']) for r in d['rows'])==42
def save(ids,edits,expected=200,**opts):
 r=cl.post(url+'/save',data={'csrf_token':token,'data':json.dumps(dict(ids=ids,edits=edits,version=d['version'],**opts))})
 print('save',len(ids),r.status_code,str(r.json)[:120])
 assert r.status_code==expected
 return r.json
assert cl.post(url+'/save').status_code==400
ids=[r['id'] for r in d['rows'] if not r['locked'] and 'ADP' not in r['description'].upper() and not r['whoId'] and not r['whyId']][:12]
locked=next(r['id'] for r in d['rows'] if r['locked'])
human=next(r for r in d['rows'] if r['reviewed'] and not r['locked'])
who,other=map(int,list(d['catalog']['who'])[:2])
why=next(int(i) for i,v in d['catalog']['why'].items() if v['what'] and v['code']=='FOOD_PURCHASES')
company=int(next(iter(d['catalog']['company'])))
save(ids[:2]+[locked],dict(who=who),409)
save([human['id']],dict(who=other if human['whoId']==who else who),409,replace=True)
save(ids[:2],dict(why=-10),409)
save([ids[0]]*2,dict(who=who),409)
assert save(ids[:10],dict(who=who,why=why,company=company))['saved']==10
save(ids[:10],dict(who=who),409)
d=load()
def row(n):return next(r for r in d['rows'] if r['id']==ids[n])
assert all(row(n)['state']=='Classificato' and row(n)['what']==d['catalog']['why'][str(why)]['what'] for n in range(10))
save(ids[:2],dict(who=other),409,replace=True)
save(ids[:1],dict(who=other),replace=True)
d=load()
assert row(0)['whoId']==other and row(0)['companyId']==company and row(0)['whyId']==why
save(ids[10:11],dict(why=why))
d=load()
assert not row(10)['whoId'] and row(10)['whyId']==why
save(ids[11:12],dict(who=who))
d=load()
assert row(11)['whoId']==who and not row(11)['whyId']
save(ids[10:11],dict(who=who))
d=load()
assert row(10)['whoId']==who and row(10)['whyId']==why
save(ids[:2],{},409,action='reconcile',checked=True)
save(ids[:1],{},409,action='reconcile',checked=False)
save(ids[10:11],{},409,action='reconcile',checked=True)
save(ids[:1],{},action='reconcile',checked=True)
d=load()
assert row(0)['locked'] and row(0)['state']=='Riconciliato'
save(ids[:1],dict(who=who),409,replace=True)
with sqlite3.connect(bak/'test.sqlite3') as z:
 assert z.execute('pragma integrity_check').fetchone()[0]=='ok'
 assert not z.execute('pragma foreign_key_check').fetchall()
z.close()
print('PASS')
import db as database
database._engine.dispose()
td.cleanup()