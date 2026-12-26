import sqlite3,json,sys
p=sys.argv[1];db=sqlite3.connect('file:'+p+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
tables=[r['name'] for r in db.execute("select name from sqlite_master where type='table'")]
pattern=('adp','registry','employee','staff','payroll','contractor','personnel','compensation','zelle','enrichment')
print('POTENTIAL_REGISTRY_ADP_TABLES',json.dumps([t for t in tables if any(v in t.lower() for v in pattern)]))
for t in tables:
 if any(v in t.lower() for v in pattern):
  print('SCHEMA',t,[r[1] for r in db.execute('pragma table_info("'+t+'")')])
if 'bank_enrichment_files' in tables:
 print('ENRICHER_TYPES',json.dumps([dict(r) for r in db.execute('select kind,count(*) as count from bank_enrichment_files group by kind')]))
if 'bank_occurrences' in tables:
 print('FOSTERR_WHO',json.dumps([dict(r) for r in db.execute("select id,canonical_name,status,category_capability from bank_occurrences where upper(canonical_name) like '%FOSTER%KING%' or upper(canonical_name) like '%FOSTERR%KING%'")]))
if 'bank_transaction_explanations' in tables:
 print('FOSTERR_TRANSACTION',json.dumps([dict(r) for r in db.execute('''SELECT t.id,t.posting_date,t.amount_minor,e.occurrence_id,e.transaction_reason_id,e.decision_status FROM financial_transactions t LEFT JOIN bank_transaction_explanations e on t.explanation_id=e.id WHERE t.id=1404''')],default=str))
