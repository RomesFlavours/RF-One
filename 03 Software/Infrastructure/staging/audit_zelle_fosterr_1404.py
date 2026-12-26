"""Read-only targeted audit of Fosterr King Zelle #1404."""
import sqlite3,json,sys
db=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True);db.row_factory=sqlite3.Row
who=db.execute("""SELECT o.id,o.canonical_name,o.default_transaction_reason_id,o.category_capability
 FROM bank_occurrences o WHERE upper(o.canonical_name) LIKE '%FOSTERR%' OR upper(o.canonical_name) LIKE '%FOSTER%'""").fetchall()
print("WHO",json.dumps([dict(r) for r in who],default=str))
rows=db.execute("""SELECT t.id,t.posting_date,t.amount_minor,t.description_original,t.source_memo,t.review_status,
 e.occurrence_id,e.transaction_reason_id,e.decision_source,e.decision_status,e.confirmed_at,
 r.code AS why_code,r.name AS why_name
 FROM financial_transactions t LEFT JOIN bank_transaction_explanations e ON e.id=t.explanation_id
 LEFT JOIN bank_transaction_reasons r ON r.id=e.transaction_reason_id
 WHERE t.id=1404 OR upper(t.description_original) LIKE '%FOSTERR KING%'
 ORDER BY t.posting_date DESC""").fetchall()
print("MOVEMENTS",json.dumps([{k:v for k,v in dict(r).items() if k!="description_original"} for r in rows],default=str))
links=db.execute("""SELECT l.transaction_id,l.file_id,l.source_ref,l.method,l.detail,f.filename
 FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id
 WHERE l.transaction_id=1404""").fetchall()
print("ENRICHMENT",json.dumps([dict(r) for r in links],default=str))
for t in ["bank_occurrence_reason_associations","bank_movement_log"]:
 if db.execute("select 1 from sqlite_master where type='table' and name=?",(t,)).fetchone():
  print("SCHEMA",t,[r[1] for r in db.execute('pragma table_info("'+t+'")')])
if who:
 ids=[r["id"] for r in who];q=",".join("?"*len(ids))
 if db.execute("select 1 from sqlite_master where type='table' and name='bank_occurrence_reason_associations'").fetchone():
  a=db.execute("""SELECT a.occurrence_id,a.transaction_reason_id,a.confirmation_count,
 a.active,r.code,r.name FROM bank_occurrence_reason_associations a
 JOIN bank_transaction_reasons r ON r.id=a.transaction_reason_id
 WHERE a.occurrence_id IN ("""+q+")",ids).fetchall()
  print("WHO_WHY_ASSOCIATIONS",json.dumps([dict(r) for r in a],default=str))
print("CATALOG_COMPENSATION",json.dumps([dict(r) for r in db.execute("""SELECT id,code,name,status FROM bank_transaction_reasons WHERE
 upper(code) LIKE '%PAYROLL%' OR upper(code) LIKE '%CONTRACT%' OR upper(code) LIKE '%1099%'""")],default=str))
