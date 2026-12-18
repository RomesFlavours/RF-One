"""Test locale. Usa un duplicato temporaneo in OneDrive per ogni esecuzione."""
import os, sqlite3
from pathlib import Path
root=Path(__file__).resolve().parent
web=root/'app/RF-One Web'
ds=root/'app/RF-One Data Store/rfone_data_store/bank_reconciliation'
db=root/'prova/rfbank-demo.sqlite3'
import tempfile
td=tempfile.TemporaryDirectory(dir=root/'prova/prima-arricchitori')
bak=Path(td.name)
a=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
c=sqlite3.connect(bak/'test.sqlite3')
a.backup(c)
c.execute('DROP TABLE IF EXISTS bank_enrichment_files')
c.commit()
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
html=page()
assert 'Carica e riconcilia' in html

from io import BytesIO
from openpyxl import Workbook
from reportlab.pdfgen.canvas import Canvas
url='/bank/work/arricchitori'
assert url in html and '<dialog id="enrichment-dialog"' in html
assert 'id="open-enrichments"' in page('/bank/work')
assert url not in page('/bank/review')
assert cl.get(url).location=='/bank/work#arricchitori'
headers={'X-RFBank-Modal':'enrichments'}
doc=cl.get(url,headers=headers).get_data(as_text=True)
assert 'data-enrichment-fragment' in doc and '<html' not in doc
assert doc.count('type="file"')==4
tok=re.search('name="csrf_token" value="([^"]+)"',doc)[1]
def pdf(lines):
 out=BytesIO()
 cv=Canvas(out)
 for i,line in enumerate(lines):cv.drawString(30,730-i*20,line)
 cv.save()
 return out.getvalue()
def documents():
 w=Workbook()
 sh=w.active
 sh.title='Payroll Summary'
 sh.append(['Name','Check Date','Net Pay','Hours','Total Paid','Tax Withheld','Deductions','Employer Liability','Total Expenses'])
 sh.append(['Demo','09/08/2026',85,8,100,15,0,5,105])
 sh.append(['Company Totals and Count 1'])
 sh.append([None,None,85,8,100,15,0,5,105])
 file=BytesIO()
 w.save(file)
 file.seek(0)
 return dict(csrf_token=tok,adp=(file,'demo.xlsx'),
   paypal=[(BytesIO(b'Date,Time,Name,Type,Status,Currency,Amount,Fees,Total,Transaction ID\n09/12/2026,10:01,Demo,Order,Completed,USD,10.00,-1.00,9.00,ABC01\n'),'activity.csv'),
           (BytesIO(pdf(['PAYPAL ACCOUNT','Statement Period','demo@example.org','ACCOUNT ACTIVITY','09/14/2026 Payment: Store','ID: ABC123','USD 10.00 -1.00 9.00'])),'statement.pdf')],
   amazon=(BytesIO(b'Order Date,Order ID,Charge Identifier,Title,ASIN\n09/15/2026,001,CHARGE1,Demo,XYZ\n'),'amazon.csv'),
   zelle=(BytesIO(pdf(['Zelle payment activity','09/12/2026 Demo $50.00'])),'payments.pdf'))
def upload(payload):
 r=cl.post(url,data=payload,headers=headers,follow_redirects=True)
 assert r.status_code==200
 return r.get_data(as_text=True)
def decide(h,action):
 return re.search('action="([^"]+/'+action+')"',h)[1]
h=upload(documents())
print([l.strip()[:180] for l in h.splitlines() if 'data-label="Esito"' in l])
assert '5 di 5' in h
cancel=cl.post(decide(h,'cancel'),data=dict(csrf_token=tok),headers=headers,follow_redirects=True)
assert 'Caricamento annullato' in cancel.get_data(as_text=True)
assert not c.execute("select 1 from sqlite_master where name='bank_enrichment_files'").fetchone()
h=upload(documents())
path=decide(h,'confirm')
assert cl.post(path).status_code==400
saved=cl.post(path,data=dict(csrf_token=tok),headers=headers,follow_redirects=True).get_data(as_text=True)
assert 'File salvati: 5' in saved and 'data-enrichment-fragment' in saved
assert 'già elaborata' in cl.post(path,data=dict(csrf_token=tok),headers=headers,follow_redirects=True).get_data(as_text=True)
assert 'Documenti salvati (5)' in saved
print(c.execute('select kind,count(*) from bank_enrichment_files group by kind').fetchall())
h=upload(dict(csrf_token=tok,amazon=documents()['amazon'],adp=(BytesIO(b'xyz'),'wrong.xlsx'),zelle=(BytesIO(b'pdf'),'wrong.pdf')))
assert 'Duplicato' in h and '0 di 3' in h and 'Conferma caricamento' not in h
for t in ['financial_transactions','bank_transaction_explanations','bank_transaction_allocations','bank_import_batches']:
 q='select * from '+t+' order by id'
 assert a.execute(q).fetchall()==c.execute(q).fetchall()
print('OK')
c.close()
a.close()
import db as database
database._engine.dispose()
td.cleanup()
