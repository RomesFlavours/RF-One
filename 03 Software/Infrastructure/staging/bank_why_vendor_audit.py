"""Read-only diagnostic for two named RF Bank vendors on a staging DB copy.

Usage: python bank_why_vendor_audit.py /path/to/sqlite-file
No writes; no personal, customer, bank, or account identifiers are printed.
"""
import json, sqlite3, sys
d=sqlite3.connect(f"file:{sys.argv[1]}?mode=ro",uri=True)
d.row_factory=sqlite3.Row
tables={row[0] for row in d.execute("SELECT name FROM sqlite_master WHERE type='table'")}
def cols(table):
    return {row['name'] for row in d.execute(f'PRAGMA table_info("{table}")')}
def qry(sql, p=()):
    return [dict(x) for x in d.execute(sql,p)]
for t in ['financial_transactions','bank_occurrences','bank_transaction_reasons',
          'bank_transaction_explanations','bank_occurrence_reason_associations']:
    if t in tables: print("SCHEMA",t,sorted(cols(t)))
if 'bank_occurrences' in tables:
    cs=cols('bank_occurrences')
    fields=[x for x in ('id','canonical_name','status','default_transaction_reason_id') if x in cs]
    print('WHO',json.dumps(qry('SELECT '+','.join(fields)+
        " FROM bank_occurrences WHERE upper(canonical_name) LIKE '%GORDON%' OR upper(canonical_name) LIKE '%OPENTABLE%'"),default=str))
if 'bank_transaction_reasons' in tables:
    cs=cols('bank_transaction_reasons')
    fields=[x for x in ('id','code','name','status') if x in cs]
    print('CATALOG',json.dumps(qry('SELECT '+','.join(fields)+
        " FROM bank_transaction_reasons WHERE upper(code) LIKE '%FOOD%' OR upper(code) LIKE '%SOFT%' OR upper(code) LIKE '%SUBSCR%' OR upper(code) LIKE '%RESERV%'"),default=str))
if 'financial_transactions' in tables:
    cs=cols('financial_transactions')
    fields=[x for x in ('id','posting_date','amount_minor','explanation_id','review_status') if x in cs]
    rows=qry('SELECT '+','.join(fields)+", case when upper(description_original) like '%GORDON%' then 'GORDON' else 'OPENTABLE' end as vendor FROM financial_transactions WHERE upper(description_original) LIKE '%GORDON FOOD%' OR upper(description_original) LIKE '%OPENTABLE%' ORDER BY posting_date DESC LIMIT 60")
    print('MOVEMENTS',json.dumps(rows,default=str))
    if 'bank_transaction_explanations' in tables:
        cs=cols('bank_transaction_explanations')
        fields=[x for x in ('id','financial_transaction_id','occurrence_id','transaction_reason_id','decision_source','decision_status','confirmed_at','explanation_notes') if x in cs]
        if 'explanation_notes' in fields:fields.remove('explanation_notes')
        print('DECISIONS',json.dumps(qry('SELECT '+','.join('e.'+f for f in fields)+
            ' FROM bank_transaction_explanations e JOIN financial_transactions t ON t.id=e.financial_transaction_id WHERE upper(t.description_original) LIKE ? OR upper(t.description_original) LIKE ? ORDER BY e.id DESC LIMIT 70',('%GORDON FOOD%','%OPENTABLE%')),default=str))
assocs=[t for t in tables if 'occurrence' in t and 'reason' in t]
print('ASSOCIATION_TABLES',json.dumps(assocs))
for table in assocs:
    cs=cols(table)
    if {'occurrence_id','transaction_reason_id'}<=cs and 'bank_occurrences' in tables:
        fields=[f for f in ('occurrence_id','transaction_reason_id','active','confirmation_count') if f in cs]
        print('ASSOCIATIONS',json.dumps(qry('SELECT '+','.join('a.'+f for f in fields)+' FROM "'+table+'" a JOIN bank_occurrences o ON o.id=a.occurrence_id WHERE upper(o.canonical_name) LIKE ? OR upper(o.canonical_name) LIKE ?',('%GORDON%','%OPENTABLE%')),default=str))
