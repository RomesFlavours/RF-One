"""Recupero offline da archivio di studio. Anteprima predefinita, --apply per salvare."""
from pathlib import Path
from collections import defaultdict,Counter
import base64,sqlite3,sys,json,hashlib,types,importlib.util,datetime,re
from decimal import Decimal
from sqlalchemy import create_engine

root=Path(__file__).resolve().parent
old=root.parent/'2026-12-18'
lab=old/'RF One/tmp/rfbank1812'
target=root/'prova/rfbank-demo.sqlite3'
def ro(p):return sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def check(cond,msg):
    if not cond:raise ValueError(msg)
src=ro(lab/'data/rfone.db')
src.row_factory=sqlite3.Row
# Solo motore storico di abbinamento. Nessuna richiesta di cambi online.
pkg=types.ModuleType('archivio')
pkg.fx_rates=types.SimpleNamespace(usd_rate=lambda *args:None)
sys.modules['archivio']=pkg
spec=importlib.util.spec_from_file_location('archivio.enrichers',lab/'code/03 Software/RF-One Data Store/rfone_data_store/bank_reconciliation/enrichers.py')
eng=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=eng
spec.loader.exec_module(eng)
files={}
links=[]
def add(key,name,data,stamp,parsed,summary,digest):
    check(sha(data)==digest,'Digest '+name)
    files[key]=(name,data,stamp,parsed,summary,digest)
def link(key,tid,ref,method,detail):
    links.append((key,tid,ref,method,detail))
for r in src.execute("select * from bank_zelle_files where status='CONFIRMED'"):
    payments=[dict(x) for x in src.execute("select * from bank_zelle_payments where file_id=?",(r['id'],))]
    add(('zelle',r['id']),r['file_name'],r['content'],r['uploaded_at'],
        dict(extracted=json.loads(r['extracted']),payments=payments),f"{r['pages']} pagine",r['digest'])
for r in src.execute("""select l.financial_transaction_id tid,l.match_method,z.*,t.amount_minor bank_amount
    from bank_transaction_document_links l join bank_source_documents d on d.id=l.source_document_id
    join bank_zelle_payments z on d.source_key='bank_zelle_payments:'||z.id
    join financial_transactions t on t.id=l.financial_transaction_id where l.status='CONFIRMED'"""):
    check(r['bank_amount']==-abs(r['amount_minor']) and r['status']=='Completed','Zelle')
    link(('zelle',r['file_id']),r['tid'],str(r['id']),r['match_method'],
         f"Zelle · {r['sent_on']} · {r['recipient'] or r['who'] or ''} · {r['memo'] or ''} · pag. {r['page']}")
check(len(links)==675,'Numero link confermati')
for r in src.execute("select * from bank_flow_artifacts where kind in ('ADP_PAYROLL_SUMMARY','PAYPAL_ACTIVITY')"):
    d=json.loads(r['payload'])
    raw=base64.b64decode(d.pop('content_b64'))
    kind='adp' if 'lines' in d else 'paypal'
    if kind=='paypal':pp=r['id']
    summary=str(len(d['lines']))+' righe' if kind=='adp' else str(len(d['events']))+' eventi'
    add((kind,r['id']),d['file_name'],raw,r['created_at'],d,summary,d['digest'])
with create_engine('sqlite://').connect() as mem:
    src.backup(mem.connection.driver_connection)
    mem.exec_driver_sql('CREATE TABLE bank_enricher_records(config_id,match_status,financial_transaction_id,source_ref,exchange_rate,rate_basis)')
    # Gli estratti Chase USA senza valuta sono confrontati in USD solo nella simulazione.
    mem.exec_driver_sql("""update payment_instruments set currency='USD' where currency is null and id in
        (select payment_instrument_id from bank_import_batches where detected_format like 'CHASE_%')""")
    for loader in ('ADP','PAYPAL'):
        recs=eng._source_records(mem,loader)
        for i,r in enumerate(recs):r['id']=i
        units=eng._units(loader,recs)
        found=eng._candidates(mem,dict(loader=loader,instrument_ids=[],id=1),units)
        freq=Counter(t['id'] for v in found.values() for t,_,_ in v)
        stats=Counter()
        for u in units:
            v=found[u.key]
            if len(v)!=1 or not v[0][1] or not v[0][2] or freq[v[0][0]['id']]!=1:
                stats['ambiguous' if v else 'unmatched']+=1
                continue
            tid=v[0][0]['id']
            key=(loader.lower(),u.records[0]['file'] if loader=='ADP' else pp)
            refs=[r['source_ref'] for r in u.records]
            desc=' · '.join(r['memo'] for r in u.records)
            label=('ADP · '+u.name+' · '+str(len(refs))+' accrediti') if loader=='ADP' else 'PayPal'
            link(key,tid,','.join(refs),'name+date+amount',f"{label} · {u.day} · {desc}")
            stats['matched']+=1
            stats['lines']+=len(refs)
        print(loader,stats)

amazon=old/'RF1/tmp/amazon_report_inputs.json'
rows=json.loads(amazon.read_bytes())['rows']
orders=defaultdict(list)
for r in rows:orders[r['Order ID']].append(r)
raw=json.dumps(dict(rows=rows),ensure_ascii=False).encode()
key=('amazon',1)
add(key,'amazon_report_inputs - estratto ordini.json',raw,datetime.datetime.now().isoformat(' ',timespec='seconds'),
    dict(rows=rows,source=amazon.name,source_digest=sha(amazon.read_bytes())),'118 articoli · estratto storico, senza CSV originale',sha(raw))
candidates=defaultdict(list)
for t in src.execute("""select t.*,i.last_four from financial_transactions t join payment_instruments i on i.id=t.payment_instrument_id
        where (description_original like '%amazon%' or description_original like '%amzn%') and amount_minor<0"""):
    for oid,items in orders.items():
        if not all(r['Currency']=='USD' and r['Order Status']=='Closed' and
                   r['Payment Identifier'].strip('="')==t['last_four'] and
                   Decimal(r['Order Net Total'])*100==-t['amount_minor'] for r in items):continue
        gap=(eng.parse_date(t['transaction_date'] or t['posting_date'])-eng.parse_date(items[0]['Order Date'])).days
        if 0<=gap<=3:candidates[t['id']].append(oid)
freq=Counter(oid for v in candidates.values() for oid in v)
for x in json.loads((amazon.parent/'amazon_order_total_matches.json').read_bytes())['matches']:
    oid=x['order_id']
    t=x['bank']
    tid=t['id']
    bank=dict(src.execute("select * from financial_transactions where id=?",(tid,)).fetchone())
    if candidates[tid]!=[oid] or freq[oid]!=1 or any(bank[k]!=v for k,v in t.items()):continue
    link(key,tid,oid,'historical+last4+date+net','Amazon · '+oid+' · '+' · '.join(r['Title'] for r in orders[oid]))
counts=Counter(k for k,*_ in links)
check(len(links)==758 and len(files)==6 and len(rows)==118,"Archivio inatteso")
print(counts,len(set(t for _,t,*_ in links)))
check(len(set(t for _,t,*_ in links))==len(links),'Sovrapposizione')
def identity(db):
    return [tuple(r) for r in db.execute("""select t.id,t.payment_instrument_id,b.sha256,t.source_row_number,t.fingerprint,
          t.posting_date,t.amount_minor,t.description_original from financial_transactions t
          join bank_import_batches b on b.id=t.import_batch_id order by t.id""")]
def guard(db):
    out={}
    for table in ('financial_transactions','bank_transaction_explanations','bank_transaction_allocations','bank_import_batches','raw_bank_transactions'):
        h=hashlib.sha256()
        for row in db.execute('select * from '+table+' order by id'):h.update(repr(tuple(row)).encode())
        out[table]=h.digest()
    return out
def verify(db):
    check(db.execute('pragma integrity_check').fetchall()==[('ok',)],'integrita')
    check(not db.execute('pragma foreign_key_check').fetchone(),'FK')
    for key,tid,ref,method,detail in links:
        check(db.execute("""select f.digest,l.source_ref,l.method,l.detail from bank_enrichment_links l
          join bank_enrichment_files f on f.id=l.file_id where transaction_id=?""",(tid,)).fetchall()==[(files[key][-1],ref,method,detail)],'link')
    for k,v in files.items():
        check(sha(db.execute('select original from bank_enrichment_files where digest=?',(v[-1],)).fetchone()[0])==v[-1],'documento')
def apply(db,baseline):
    db.execute('pragma foreign_keys=ON')
    db.execute('begin immediate')
    with db:
        check(guard(db)==baseline and len(identity(db))==3299 and identity(db)==identity(src),'Movimenti cambiati')
        db.execute("""CREATE TABLE IF NOT EXISTS bank_enrichment_files (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, filename TEXT NOT NULL,
            digest TEXT NOT NULL UNIQUE, summary TEXT NOT NULL, created_at TEXT NOT NULL,
            account_id INTEGER NOT NULL, original BLOB NOT NULL, parsed_json TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS bank_enrichment_links (
            transaction_id INTEGER NOT NULL REFERENCES financial_transactions(id),
            file_id INTEGER NOT NULL REFERENCES bank_enrichment_files(id),
            source_ref TEXT NOT NULL,method TEXT NOT NULL,detail TEXT NOT NULL,
            PRIMARY KEY(transaction_id,file_id),UNIQUE(file_id,source_ref))""")
        ids={}
        for k,(name,data,stamp,parsed,summary,digest) in files.items():
            db.execute("""insert into bank_enrichment_files(kind,filename,digest,summary,created_at,account_id,original,parsed_json)
                values (?,?,?,?,?,1,?,?) on conflict(digest) do nothing""",
                (k[0],name,digest,summary+' · '+str(counts[k])+' movimenti abbinati',stamp,data,json.dumps(parsed,ensure_ascii=False)))
            ids[k]=db.execute('select id from bank_enrichment_files where digest=?',(digest,)).fetchone()[0]
        db.executemany("""insert into bank_enrichment_links values(?,?,?,?,?) on conflict(transaction_id,file_id) do nothing""",
            [(tid,ids[k],ref,method,detail) for k,tid,ref,method,detail in links])
        verify(db)
        check(guard(db)==baseline,'Dati modificati')
trial=sqlite3.connect(':memory:')
with ro(target) as live:live.backup(trial)
baseline=guard(trial)
apply(trial,baseline)
apply(trial,baseline)
print('Simulazione e ripetizione OK')
if sys.argv[1:]==['--apply']:
    folder=root/'prova/prima-recupero-arricchitori'
    folder.mkdir(exist_ok=True)
    backup=folder/('backup-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'.sqlite3')
    backup.touch(exist_ok=False)
    with ro(target) as live,sqlite3.connect(backup) as copy:
        live.backup(copy)
        check(guard(copy)==baseline and copy.execute('pragma integrity_check').fetchone()==('ok',),'Backup')
    print(backup)
    db=sqlite3.connect(target.as_uri()+'?mode=rw',uri=True)
    apply(db,baseline)
    db.close()
    with ro(target) as db:
        verify(db)
        check(guard(db)==baseline,'Controllo finale')
        print(db.execute("select count(*),count(explanation_id),sum(review_status='REVIEWED') from financial_transactions").fetchone())
        print('Verifica completata')
