"""Read-only data shape audit for Zelle Pay / ADP +7 rule."""
import sqlite3,sys,json,collections,datetime,re
db=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True);db.row_factory=sqlite3.Row
reasons=[dict(x) for x in db.execute("SELECT id,code,name,status,accounting_classification_id FROM bank_transaction_reasons WHERE upper(code||' '||name) LIKE '%1099%' OR upper(code||' '||name) LIKE '%CONTRACT%' OR upper(code||' '||name) LIKE '%PAYROLL%' OR upper(code||' '||name) LIKE '%LABOR%'")]
print('COMPENSATION_WHYS',json.dumps(reasons))
for fid,raw in db.execute("SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='adp'"):
    x=json.loads(raw);rows=x.get('lines') or []
    bydate=collections.Counter(str(row.get('check_date')) for row in rows if not row.get('is_void'))
    names=collections.defaultdict(list)
    for row in rows:
        if row.get('name') and row.get('check_date') and not row.get('is_void'):
            names[' '.join(row['name'].upper().split())].append(row['check_date'])
    spans=[max(datetime.date.fromisoformat(max(ds)) .toordinal()-datetime.date.fromisoformat(min(ds)).toordinal(),0) for ds in names.values()]
    print('ADP_ROSTER_PROFILE',json.dumps({'id':fid,'label':x.get('company'),'period_from':x.get('period_from'),'period_to':x.get('period_to'),'employees':len(names),'check_dates':sorted(bydate.items())[:18],'last_check_dates':sorted(bydate.items())[-12:],'employee_span_days':sorted(spans)}))
zfiles={f:json.loads(raw) for f,raw in db.execute("SELECT id,parsed_json FROM bank_enrichment_files WHERE kind='zelle'")}
pay=[];tip=[];blank=[];misc=[]
for txn,fid,ref,detail,reason,ds in db.execute("""
SELECT t.id,l.file_id,l.source_ref,l.detail,e.transaction_reason_id,e.decision_source
FROM bank_enrichment_links l JOIN bank_enrichment_files f ON f.id=l.file_id
JOIN financial_transactions t ON t.id=l.transaction_id
LEFT JOIN bank_transaction_explanations e ON e.id=t.explanation_id WHERE f.kind='zelle' """):
    p=next((x for x in zfiles[fid].get('payments',[]) if str(x.get('id'))==ref),None)
    if not p:continue
    memo=' '.join(str(p.get('memo') or '').upper().split())
    if re.search(r'\bPAY$',memo):pay.append((txn,reason,ds,memo))
    elif re.search(r'\bTIPS?$',memo):tip.append((txn,reason))
    elif not memo:blank.append((txn,reason))
    else:misc.append((txn,reason,memo))
print('ZELLE_MEMO_STATS',json.dumps({'pay':len(pay),'pay_missing':sum(y is None for _,y,_,_ in pay),'pay_rule':sum(ds=='RULE' for _,y,ds,_ in pay),'tips':len(tip),'tips_missing':sum(y is None for _,y in tip),'blank':len(blank),'blank_missing':sum(y is None for _,y in blank),'other':len(misc)}))
print('PAY_SAMPLE',json.dumps(pay[:9]))
print('WHO_ALIAS_SCHEMA',json.dumps([x[1] for x in db.execute("PRAGMA table_info(bank_occurrence_aliases)")]))
