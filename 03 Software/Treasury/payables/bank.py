import boto3,json,time,sqlite3,hashlib,re
def key(x):
 s=re.sub('[^a-z0-9]','',str(x or '').lower())
 return hashlib.sha256(s.encode()).hexdigest() if s else None
def extract(db):
 db.row_factory=sqlite3.Row
 db.execute('pragma query_only=on')
 db.execute('pragma trusted_schema=off')
 rows=[]
 for x in db.execute("""select t.id,t.external_transaction_id ext,t.reference,t.amount_minor,
 t.posting_date,t.status,p.currency,p.instrument_type,l.legal_name,t.counterparty_name,t.payee_normalized
 from financial_transactions t join payment_instruments p on p.id=t.payment_instrument_id
 join legal_entities l on l.id=p.legal_entity_id
 where t.amount_minor<0 and t.duplicate_status='NONE' and t.duplicate_of_transaction_id is null
 and t.accounting_status='CANONICAL' and t.accounting_settlement_account_id is null
 and t.related_external_transaction_id is null and t.classification in ('UNKNOWN','EXPENSE','PURCHASE')
 and t.status in ('COMPLETED','UNKNOWN') and t.posting_date is not null
 and not exists(select 1 from financial_transactions u where u.related_external_transaction_id=t.external_transaction_id)
 and not exists(select 1 from bank_invoice_matches m where m.financial_transaction_id=t.id and m.status='REJECTED')"""):
  vendor=key(x['counterparty_name'] or x['payee_normalized'])
  if not vendor:continue
  rows.append(dict(id=str(x['id']),company=key(x['legal_name']),vendor=vendor,ref=key(x['reference']),
   provider=key(x['ext']),cents=-x['amount_minor'],posted=x['posting_date'],kind=x['instrument_type'],
   definite=x['status']=='COMPLETED' and x['currency']=='USD'))
 return rows
def handler(event,context):
 s=boto3.client('s3')
 bucket='rfone-staging-build-418674484214-us-east-1'
 body=s.get_object(Bucket=bucket,Key='bank-uat/private/state.sqlite3')['Body'].read()
 with sqlite3.connect(':memory:') as db:
  db.deserialize(body)
  rows=extract(db)
  count=db.execute('select count(*) from financial_transactions').fetchone()[0]
 s.put_object(Bucket=bucket,Key='treasury-uat/projected/bank.json',Body=json.dumps(dict(at=time.time(),rows=rows)).encode(),ServerSideEncryption='AES256')
 return dict(scanned=count,projected=len(rows),definite=sum(x['definite'] for x in rows))
