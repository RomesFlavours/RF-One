from pathlib import Path
import sys
module=sys.argv[1]
import os,sys,time
from flask import Flask,session,render_template_string
import native_returns as nr
app=Flask(__name__,template_folder='templates' if Path('templates/return_status.html').exists() else '.')
app.secret_key='test-only-local'
data={'at':time.time(),'module':module,'demo':False,'movements':{},'invoices':{},'pending':[]}
for site,mid in [('WP','12'),('MD','14')]:
    data['movements'][mid]=dict(id=mid,company=site,order='POUT-'+site,kind='BANK_ACCOUNT',amount=3000,supplier='Vendor',posted='2026-12-30',allocations=[dict(id=site+str(i),number=site+str(i),amount=n) for i,n in [(1,1100),(2,1900)]])
    data['invoices'][site]=dict(id=site,version='1',company=site,supplier='Vendor',number=site+'1',due=None,total=3600,paid=1100,status='PARTIALLY PAID',balance=2500,reserved=0,orders=[],movements=[],issues=[])
path=nr.mount(app,module,lambda:session.get('auth')=='owner',lambda _:data)
@app.get('/bank/movimenti')
def movements():
 return '<html><body><table><tr data-transaction-id="12"><td>WP</td></tr></table></body></html>'
cl=app.test_client()
assert cl.get(path).status_code==403
with cl.session_transaction() as s:s['auth']='owner'
for site,mid in [('WP','12'),('MD','14')]:
 html=cl.get(path+'?record='+(site if module=='purchasing' else mid))
 assert html.status_code==200 and site in html.text
 if module=='bank':
  assert 'POUT-'+site in html.text and site+'1' in html.text and site+'2' in html.text
  assert 'record=12' in cl.get('/bank/movimenti').text
 else:
  assert '$25.00' in html.text
  if Path('templates/invoices.html').exists():assert 'rf_purchasing_payment' in open('templates/invoices.html').read() and 'rf_purchasing_payment' in open('templates/review.html').read()
 print('RF',module,site,'render OK')
data['at']=0
assert cl.get(path).status_code==503
print('RF stale and unauthorized blocked')
