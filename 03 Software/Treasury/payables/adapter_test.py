"""Contract tests using synthetic source records, without cloud access."""
import sqlite3,sys,types,importlib.util
if not importlib.util.find_spec("boto3"):
 for name in ("boto3","boto3.dynamodb","boto3.dynamodb.types"):
  sys.modules[name]=types.ModuleType(name)
 sys.modules['boto3.dynamodb.types'].TypeDeserializer=None
import bank,invoices
db=sqlite3.connect(':memory:')
db.executescript("""
create table legal_entities(id int,legal_name text);
create table payment_instruments(id int,legal_entity_id int,currency text,instrument_type text);
create table financial_transactions(id int,external_transaction_id text,reference text,amount_minor int,posting_date text,status text,counterparty_name text,payee_normalized text,payment_instrument_id int,duplicate_status text,duplicate_of_transaction_id int,accounting_status text,accounting_settlement_account_id int,related_external_transaction_id text,classification text);
create table bank_invoice_matches(financial_transaction_id int,status text);
""")
for i,site in enumerate(['WP','MD'],1):
 db.execute("insert into legal_entities values(?,?)",(i,site))
 db.execute("insert into payment_instruments values(?,?,'USD','BANK_ACCOUNT')",(i,i))
 db.execute("insert into financial_transactions values(?,?,'INV-4',-2199,'2026-12-25','COMPLETED','Demo',null,?,'NONE',null,'CANONICAL',null,null,'EXPENSE')",(i,'tx-'+site,i))
 item={'id':site+'-4','status':'VERIFIED','receiving_status':'MATCHED','confirmed':{'company_id':site,'complete_source':True,'supplier_id':'test','arithmetic':{'total_minor':2199,'difference_minor':0,'status':'OK'},'header':{'invoice_number':'INV-4','supplier_name':'Demo','currency':'USD'}}}
 rec=invoices.invoice(item,{site:site})
 assert rec['total']==2199 and not rec['issues']
 item['receiving_status']='WITH_DIFFERENCES'
 assert invoices.invoice(item,{site:site})['issues']
 m=bank.extract(db)[-1]
 db.execute("pragma query_only=off")
 assert m['company']==bank.key(site) and m['vendor']==bank.key('Demo') and m['cents']==2199 and m['definite']
 print(site,'OK')
db.execute("update financial_transactions set accounting_settlement_account_id=1 where id=1")
db.execute("update financial_transactions set duplicate_status='DUPLICATE' where id=2")
assert not bank.extract(db)
print('Settlement and duplicate excluded')
