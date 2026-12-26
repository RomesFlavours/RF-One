"""Bank evidence readers. Decisions are always resolved from live records."""
import re,json,unicodedata
from datetime import datetime
from decimal import Decimal
from sqlalchemy import text,inspect
def norm(x):
 return ' '.join(unicodedata.normalize('NFKC',str(x or '')).upper().split())
def payment_rows(pages):
 out=[]
 for page,raw in enumerate(pages,1):
  s=unicodedata.normalize('NFKC',raw or '')
  for match in re.finditer(r'(?m)^([A-Za-z]{3} \d{1,2}, \d{4})[ \t]+Completed[ \t]+([^\n]+)\n(?:"([^"]*)"\n)?In moments[ \t]+\$([\d,]+\.\d\d)[ \t]*$',s):
   date,name,memo,amount=match.groups()
   try: day=datetime.strptime(date,'%b %d, %Y').date().isoformat()
   except ValueError:continue
   out.append(dict(id=str(page)+'-'+str(match.start()),page=page,sent_on=day,status='Completed',direction='OUT',recipient=name.strip(),memo=(memo or '').strip(),amount_minor=int(Decimal(amount.replace(',',''))*100),doubt=False))
 return out
def extract(data):
 pages=data.get('pages',[])
 data['payments']=payment_rows(pages)
 data['manual_review']=not data['payments'] or len(data['payments'])!=sum(x.count('Completed') for x in pages)
 return data
def migrate_pdf(db):
 for fid,raw in db.execute(text("select id,parsed_json from bank_enrichment_files where kind='zelle'")).all():
  d=json.loads(raw)
  if 'pages' in d and 'payments' not in d:
   extract(d)
   db.execute(text('update bank_enrichment_files set parsed_json=:data,summary=:s where id=:i'),dict(i=fid,data=json.dumps(d),s=str(len(d['payments']))+' pagamenti estratti'+(' · verifica manuale' if d['manual_review'] else '')))
def structured(db):
 data={}
 for fid,kind,raw in db.execute(text("select id,kind,parsed_json from bank_enrichment_files where kind in ('zelle','historical_purpose')")):
  d=json.loads(raw)
  for p in d.get('payments',[]):
   if p.get('status')=='Completed' and not p.get('conflict') and not p.get('doubt'):
    data[fid,str(p['id'])]=(kind,norm(p.get('memo')))
  for p in d.get('records',[]):
   data[fid,str(p.get('ref'))]=(kind,norm(p.get('purpose')))
 return data
def manual(db):
 if not inspect(db.connection()).has_table('bank_movement_log'):return {}
 db.execute(text('CREATE TABLE IF NOT EXISTS bank_field_choices(seq INTEGER PRIMARY KEY,batch TEXT,tid INTEGER,who INTEGER,why INTEGER, UNIQUE(batch,tid))'))
 db.execute(text('CREATE TABLE IF NOT EXISTS bank_choice_offset(id INTEGER PRIMARY KEY, last_row INTEGER)'))
 offset=db.scalar(text('select last_row from bank_choice_offset where id=1')) or 0
 pending=db.execute(text('select rowid,batch,payload from bank_movement_log where rowid>:n order by rowid'),dict(n=offset)).all()
 for pos,batch,payload in pending:
  for tid,before,delta in json.loads(payload)['changes']:
   if not ('who' in delta or 'why' in delta):continue
   old=db.execute(text('select who,why from bank_field_choices where tid=:tid order by seq desc limit 1'),dict(tid=tid)).first() or (None,None)
   w=delta.get('who',before.get('who'))
   y=delta.get('why',before.get('why'))
   db.execute(text('insert or ignore into bank_field_choices(batch,tid,who,why) values(:b,:t,:w,:y)'),dict(b=batch,t=tid,w=w if 'who' in delta or w==old[0] else None,y=y if 'why' in delta or ('who' not in delta and y==old[1]) else None))
 if pending:db.execute(text('insert or replace into bank_choice_offset values(1,:n)'),dict(n=pending[-1][0]))
 return {(b,t):(w,y) for b,t,w,y in db.execute(text('select batch,tid,who,why from bank_field_choices'))}

def upgrade(db):
 from . import recognition
 db.execute(text("CREATE TABLE IF NOT EXISTS stage_bank_repairs (name TEXT PRIMARY KEY)"))
 if not db.execute(text("INSERT OR IGNORE INTO stage_bank_repairs VALUES ('dynamic-bank-v1')")).rowcount:return False
 db.info['bank_full_scan']=True
 recognition.reconcile_zelle(db)
 recognition.learn_confirmed(db)
 db.info.pop('bank_full_scan',None)
 return True
