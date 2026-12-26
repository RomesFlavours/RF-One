import sqlite3,json
d=sqlite3.connect('file:/tmp/bank_alyssa.sqlite3?mode=ro',uri=True);d.row_factory=sqlite3.Row
for t in ['bank_enrichment_links','bank_enrichment_files','financial_transactions','bank_transaction_explanations','bank_transaction_reasons']:
 print('SCHEMA',t, [r[1] for r in d.execute('pragma table_info("'+t+'")')])
q="""SELECT t.id,t.posting_date,t.amount_minor,t.description_original,t.source_memo,t.explanation_id,e.occurrence_id,e.transaction_reason_id,e.decision_source,e.decision_status, r.code as why_code FROM financial_transactions t LEFT JOIN bank_transaction_explanations e ON e.id=t.explanation_id LEFT JOIN bank_transaction_reasons r ON r.id=e.transaction_reason_id WHERE t.id=1424"""
rows=list(d.execute(q))
print('MOVEMENT',json.dumps([dict(r) for r in rows],default=str))
links=list(d.execute("SELECT l.file_id,l.source_ref,l.method,l.detail,f.filename,f.kind,f.parsed_json FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id WHERE l.transaction_id=1424"))
for l in links:
 print('LINK',json.dumps({k:l[k] for k in ('file_id','source_ref','method','detail','filename','kind')},default=str))
 parsed=json.loads(l['parsed_json'] or '{}')
 print('PARSED_KEYS',list(parsed.keys()))
 payments=parsed.get('payments',[])
 print('PAYMENTS_COUNT',len(payments))
 print('ALYSSA_ENTRIES',json.dumps([r for r in payments if 'alyssa' in json.dumps(r).lower()][:14],default=str))
print('WHO_OTHER',json.dumps([dict(r) for r in d.execute("select t.id,t.posting_date,t.amount_minor,e.occurrence_id,e.transaction_reason_id,r.code as why_code from financial_transactions t join bank_transaction_explanations e on t.explanation_id=e.id left join bank_transaction_reasons r on e.transaction_reason_id=r.id where t.description_original like '%Alyssa Monacelli%' order by t.posting_date")],default=str))
