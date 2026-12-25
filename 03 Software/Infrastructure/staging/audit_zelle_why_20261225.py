"""Strictly read-only Zelle enrichment audit against an isolated Bank staging snapshot."""
import sqlite3, json, sys, re
from collections import Counter, defaultdict

db=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True)
db.row_factory=sqlite3.Row
q=lambda sql, p=(): [dict(r) for r in db.execute(sql,p)]
tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
assert {'bank_enrichment_files','bank_enrichment_links','financial_transactions',
        'bank_transaction_explanations','bank_occurrences','bank_transaction_reasons'}<=tables

zelle=q("""SELECT t.id,t.description_original,t.amount_minor,t.posting_date,
                    t.source_memo,t.review_status,t.accounting_status,
                    e.occurrence_id,e.transaction_reason_id,e.decision_source,e.decision_status,
                    o.canonical_name AS who_name,
                    r.code AS why_code,
                    l.file_id,l.method,l.detail,l.source_ref
            FROM financial_transactions t
            LEFT JOIN bank_transaction_explanations e ON e.id=t.explanation_id
            LEFT JOIN bank_occurrences o ON o.id=e.occurrence_id
            LEFT JOIN bank_transaction_reasons r ON r.id=e.transaction_reason_id
            LEFT JOIN bank_enrichment_links l ON l.transaction_id=t.id AND l.file_id IN
                (SELECT id FROM bank_enrichment_files WHERE kind='zelle')
            WHERE upper(t.description_original) LIKE 'ZELLE PAYMENT TO %'
            ORDER BY t.id""")
ids={r['id'] for r in zelle}
# There should be exactly one Zelle enrichment for a bank movement; report violations.
by_id=defaultdict(list)
for r in zelle:by_id[r['id']].append(r)
unique=[v[0] for v in by_id.values()]
count=lambda test:sum(bool(test(r)) for r in unique)
print('OVERVIEW',json.dumps({
 'zelle_bank_movements':len(unique),
 'zelle_links_present':count(lambda r:r['file_id'] is not None),
 'unlinked':count(lambda r:r['file_id'] is None),
 'matched_zelle_with_why':count(lambda r:r['file_id'] is not None and r['transaction_reason_id'] is not None),
 'matched_zelle_missing_why':count(lambda r:r['file_id'] is not None and r['transaction_reason_id'] is None),
 'zelle_missing_why_all':count(lambda r:r['transaction_reason_id'] is None),
 'zelle_source_memo_empty':count(lambda r:not (r['source_memo'] or '').strip()),
 'multiple_zelle_links':sum(len(v)>1 for v in by_id.values()),
 'reviewed_missing_why':count(lambda r:r['review_status']=='REVIEWED' and r['transaction_reason_id'] is None),
 'source_rule_missing_why':count(lambda r:r['decision_source']=='RULE' and r['transaction_reason_id'] is None),
}))
files=q("""SELECT id,filename,summary,created_at,parsed_json
FROM bank_enrichment_files WHERE kind='zelle' ORDER BY id""")
print('FILES',json.dumps([{
    'id':f['id'],'filename':f['filename'],'summary':f['summary'],'created_at':f['created_at'],
    'parsed_payments':len(json.loads(f['parsed_json']).get('payments',[]))}
    for f in files]))
reason_codes={r['id']:r['code'] for r in q('SELECT id,code FROM bank_transaction_reasons')}
assoc=q("""SELECT a.occurrence_id,a.transaction_reason_id,a.active,a.confirmation_count
            FROM bank_occurrence_reason_associations a""") if 'bank_occurrence_reason_associations' in tables else []
assoc_by_who=defaultdict(list)
for a in assoc:
 if a['active']:assoc_by_who[a['occurrence_id']].append(reason_codes.get(a['transaction_reason_id']))
memos=defaultdict(lambda: Counter())
for r in unique:
 if r['file_id'] is None: category='UNLINKED'
 else:
  parts=(r['detail'] or '').split(' · ')
  memo=parts[3].strip() if len(parts)>=5 else ''
  v=memo.upper().strip()
  if re.search(r'\bTIPS?$',v): category='TIPS'
  elif re.search(r'\bPAY(?:ROLL)?(?: - [\d.]+H BY \$[\d.]+)?$',v):category='PAY'
  elif 'HOOD CLEANING' in v:category='HOOD_CLEANING'
  elif re.match(r'^(?:WINDOWS? CLEANING|CLEANING)',v):category='CLEANING'
  elif v: category='OTHER_MEMO'
  else:category='EMPTY_MEMO'
 memos[category]['total']+=1
 if r['transaction_reason_id'] is None:memos[category]['missing_why']+=1
 else:memos[category]['classified']+=1
print('MEMO_CATEGORY',json.dumps(dict(memos),sort_keys=True))
by_reason=Counter(r['why_code'] or '<NONE>' for r in unique if r['file_id'] is not None)
print('REASON_DISTRIBUTION',json.dumps(by_reason.most_common(20)))
missing_by_payee=Counter((r['who_name'] or '<WHO MISSING>') for r in unique if r['file_id'] is not None and r['transaction_reason_id'] is None)
print('MISSING_BY_PAYEE_TOP',json.dumps(missing_by_payee.most_common(18)))
ignas=[r for r in unique if 'IGNAS TAMOSAUSKAS' in (r['description_original'] or '').upper()]
print('IGNAS',json.dumps({
 'count':len(ignas),'links':sum(r['file_id'] is not None for r in ignas),
 'why_missing':sum(r['transaction_reason_id'] is None for r in ignas),
 'who_ids':sorted({r['occurrence_id'] for r in ignas if r['occurrence_id']}),
 'role_association_codes':{str(i):assoc_by_who[i] for i in {r['occurrence_id'] for r in ignas if r['occurrence_id']}},
 'memos':sorted({(r['detail'] or '').split(' · ')[3] if len((r['detail'] or '').split(' · '))>=5 else '' for r in ignas})[:22],
 'linked_method':Counter(r['method'] or 'UNKNOWN' for r in ignas),
 'why_sources':Counter(r['decision_source'] or 'NONE' for r in ignas),
},default=list))
if 'category_capability' in [x['name'] for x in db.execute("PRAGMA table_info('bank_occurrences')")]:
 print('IGNAS_CAPABILITY',json.dumps(q("SELECT id,canonical_name,category_capability,capability_source,capability_evidence FROM bank_occurrences WHERE upper(canonical_name) LIKE '%IGNAS%'")))
