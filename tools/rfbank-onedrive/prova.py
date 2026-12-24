import os,sys,secrets,sqlite3
from pathlib import Path
root=Path(__file__).resolve().parent
web=root/'app'/'RF-One Web'
dbfile=root/'prova'/'rfbank-demo.sqlite3'
os.chdir(web)
sys.path[:0]=[str(web),str(web.parent/'RF-One Data Store')]
for k in list(os.environ):
 if k.startswith(('AWS_','RFONE_','OPENAI_','ALEMBIC_','PG','DATABASE_')):os.environ.pop(k)
url='sqlite:///'+dbfile.as_posix()
os.environ.update(RFONE_DATABASE_URL=url,RFONE_FLASK_SECRET_KEY=secrets.token_hex(32),AWS_EC2_METADATA_DISABLED='true',AWS_CONFIG_FILE=os.devnull,AWS_SHARED_CREDENTIALS_FILE=os.devnull,RFONE_LOCAL_ENV_PC='RFBank',RFONE_LOCAL_ENV_KIND='TEST',RFONE_LOCAL_ENV_LABEL='PROVA - COPIA DI STUDIO',RFONE_LOCAL_ENV_DB=dbfile.name)
def isolate(event,args):
 if (event=='socket.connect' and args[1][0]!='127.0.0.1') or event=='subprocess.Popen':raise PermissionError('Prova offline')
 if event=='sqlite3.connect' and str(args[0])!=':memory:' and Path(args[0]).resolve()!=dbfile:raise PermissionError('Solo database demo')
sys.addaudithook(isolate)
from rfone_data_store.database import run_migrations_to_head
if sys.argv[1:]==['schema']:
 run_migrations_to_head(url)
 sys.exit()
if not dbfile.is_file():raise RuntimeError('Database di prova mancante')
with sqlite3.connect(dbfile) as cx:
 tables=cx.execute("select name,sql from sqlite_master where type='table' and instr(sql,'bank_import_batches__old')>0").fetchall()
 if tables:
  assert len(tables)==6
  cx.execute("pragma foreign_keys=off")
  cx.execute("begin immediate")
  for n,s in tables:
   assert not cx.execute(f'select 1 from "{n}" limit 1').fetchone()
   extra=cx.execute("select sql from sqlite_master where tbl_name=? and type in ('index','trigger') and sql is not null",(n,)).fetchall()
   cx.execute(f'drop table "{n}"')
   cx.execute(s.replace('bank_import_batches__old','bank_import_batches'))
   for stmt, in extra:cx.execute(stmt)
  assert cx.execute('pragma integrity_check').fetchone()==('ok',)
cx.close()
import app as website
from db import SessionFactory,DB_URL
assert DB_URL==url

from rfone_data_store import models as m,rfone_account_service as accounts
from rfone_data_store.bank_reconciliation import configuration as config
from datetime import date
from flask import request,abort,redirect,session
import auth
with SessionFactory() as db:
 user=db.query(m.RFOneAccount).filter_by(username='demo_bank').one_or_none()
 if not user:
  accounts.create_account(db,username='demo_bank',display_name='Prova RFBank',password='Demo!4'+secrets.token_hex(16),status='ACTIVE',is_admin=False)
  db.commit()
  user=db.query(m.RFOneAccount).filter_by(username='demo_bank').one()
 accounts.set_domain_access(db,account_id=user.id,domain_code='BANK',enabled=True,role_code=None)
 uid,version=user.id,user.session_version
 db.commit()
app=website.app
app.config['BANK_IMPORT_STAGING_DIR']=str(root/'prova'/'importazioni')
app.config.update(SESSION_COOKIE_NAME='rfbank_prova_5192',SESSION_COOKIE_SECURE=False,SESSION_COOKIE_SAMESITE='Strict')
@app.before_request
def local_only():
 if request.host!='127.0.0.1:5192':abort(403)
 if request.path in ['/','/login']:return redirect('/bank/review')
 if not request.path.startswith(('/bank','/static/','/shared-ui/','/shared/','/assets/','/brand/','/shared-brand/','/favicon')):abort(403)
 if not auth.current_account_id():auth.log_in(uid,version)
@app.after_request
def demo(response):
 response.headers['Content-Security-Policy']="default-src 'self' 'unsafe-inline' data: blob:; connect-src 'self'; form-action 'self'; frame-ancestors 'none'"
 if request.path not in ('/bank/review','/bank/movimenti') and response.mimetype=='text/html' and not response.direct_passthrough:
  response.set_data(response.get_data().replace(b'</body>',b'<div style="position:fixed;right:8px;bottom:5px;z-index:99999;background:#813900;color:white;padding:4px 10px;border-radius:5px;font:12px sans-serif;pointer-events:none">PROVA LOCALE &middot; COPIA DI STUDIO</div></body>'))
 return response
from waitress import serve
serve(app,host='127.0.0.1',port=5192,threads=4)
