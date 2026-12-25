"""Read-only audit of Zelle enrichment for Ignas Tamosauskas in Bank staging."""
import sqlite3, json, sys
db=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True)
db.row_factory=sqlite3.Row
tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
for table in ('bank_enrichment_files','bank_enrichment_links','bank_occurrences','bank_occurrence_reason_associations','bank_transaction_reasons','bank_transaction_explanations','financial_transactions'):
    if table in tables:
        print('SCHEMA',table,json.dumps([r[1] for r in db.execute('PRAGMA table_info("'+table+'")')]))
print('ZELLE_TABLES',json.dumps(sorted(t for t in tables if 'zelle' in t.lower() or 'enrich' in t.lower())))
if 'bank_occurrences' in tables:
    print('WHO',json.dumps([dict(r) for r in db.execute("SELECT id,canonical_name,status,default_transaction_reason_id FROM bank_occurrences WHERE upper(canonical_name) LIKE '%IGNAS%'")]))
rows=list(db.execute("""
SELECT t.id,t.posting_date,t.amount_minor,t.description_original,t.source_memo,t.explanation_id,
t.review_status,e.occurrence_id,e.transaction_reason_id,e.decision_source,e.decision_status,e.explanation_notes
FROM financial_transactions t
LEFT JOIN bank_transaction_explanations e ON e.id=t.explanation_id
WHERE upper(t.description_original) LIKE '%IGNAS TAMO%'
ORDER BY t.posting_date DESC"""))
print('MOVEMENTS',json.dumps([{
    'id':r['id'],'date':r['posting_date'],'amount_minor':r['amount_minor'],
    'description':(r['description_original'] or '')[:100],'memo':(r['source_memo'] or '')[:150],
    'explanation_id':r['explanation_id'],'who':r['occurrence_id'],'why':r['transaction_reason_id'],
    'decision_source':r['decision_source'],'decision_status':r['decision_status'],
    'notes':(r['explanation_notes'] or '')[:200]} for r in rows],default=str))
if 'bank_enrichment_links' in tables and 'bank_enrichment_files' in tables and rows:
    ids=[r['id'] for r in rows]; marks=','.join('?'*len(ids))
    sql='SELECT l.transaction_id,f.kind,f.filename,l.detail FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id WHERE l.transaction_id IN ('+marks+') ORDER BY l.transaction_id DESC'
    print('ENRICHMENT',json.dumps([{'id':r['transaction_id'],'kind':r['kind'],'file':r['filename'],'detail':(r['detail'] or '')[:230]} for r in db.execute(sql,ids)],default=str))
if 'bank_occurrence_reason_associations' in tables:
    print('ASSOCIATIONS',json.dumps([dict(r) for r in db.execute("SELECT a.occurrence_id,a.transaction_reason_id,a.active,a.confirmation_count FROM bank_occurrence_reason_associations a JOIN bank_occurrences o ON o.id=a.occurrence_id WHERE upper(o.canonical_name) LIKE '%IGNAS%'")]))
if 'bank_transaction_reasons' in tables:
    print('RELEVANT_WHYS',json.dumps([dict(r) for r in db.execute("SELECT id,code,name,status FROM bank_transaction_reasons WHERE upper(code) LIKE '%TIP%' OR upper(code) LIKE '%LABOR%' OR upper(code) LIKE '%PAYROLL%' OR upper(code) LIKE '%REIMBURSE%'")]))
