#!/bin/bash
set -euo pipefail
BASE=https://q5pnyrdr6h.us-east-1.awsapprunner.com
B=rfone-staging-build-418674484214-us-east-1

STATUS=$(curl -sS --connect-timeout 8 --max-time 25 -o /tmp/zelle-r12-health -w '%{http_code}' "$BASE/health")
echo "ZELLE_ADP_R12_HEALTH_HTTP $STATUS"
test "$STATUS" = 200
STATUS=$(curl -sS --connect-timeout 8 --max-time 25 -o /tmp/zelle-r12-js -w '%{http_code}' "$BASE/static/js/bank-movements.js?build=zelle-adp-r12")
echo "ZELLE_ADP_R12_JS_HTTP $STATUS"
test "$STATUS" = 200
grep -q 'consolidationDialog' /tmp/zelle-r12-js
grep -q 'newWhoDialog' /tmp/zelle-r12-js
STATUS=$(curl -sS --connect-timeout 8 --max-time 25 -o /dev/null -w '%{http_code}' "$BASE/bank/movimenti")
echo "ZELLE_ADP_R12_AUTH_HTTP $STATUS"
test "$STATUS" = 302

aws s3 cp "s3://$B/source/zelle-pay-adp-live-check-20261226.sqlite3" /tmp/livebank.sqlite3 >/dev/null
python3 - <<'PY'
import sqlite3,json
db=sqlite3.connect('file:/tmp/livebank.sqlite3?mode=ro',uri=True);db.row_factory=sqlite3.Row
bank=db.execute("select count(*) from financial_transactions").fetchone()[0]
who=db.execute("select count(*) from bank_occurrences").fetchone()[0]
r=db.execute("""SELECT t.id,e.transaction_reason_id,q.code,e.decision_source,e.decision_status
FROM financial_transactions t JOIN bank_transaction_explanations e ON e.id=t.explanation_id
JOIN bank_transaction_reasons q ON q.id=e.transaction_reason_id WHERE t.id=1404""").fetchone()
mapping=[dict(x) for x in db.execute("select purpose,transaction_reason_id from bank_zelle_pay_purpose_mapping order by purpose")]
assert bank==3299 and len(mapping)==2 and r['code']=='CONTRACT_LABOR_1099' and r['decision_source']=='RULE'
assert db.execute("select count(*) from bank_enrichment_files where kind='adp'").fetchone()[0]==2
print('ZELLE_ADP_R12_LIVE_DB_PASS',json.dumps({
  'bank_movements':bank,'who_count':who,'fosterr_1404_why':r['code'],
  'fosterr_decision_status':r['decision_status'],
  'zelle_only_reason_mappings':len(mapping),'adp_enrichment_files':2
}))
PY
rm -f /tmp/livebank.sqlite3
echo 'ZELLE_ADP_R12_LIVE_SMOKE_PASS'
