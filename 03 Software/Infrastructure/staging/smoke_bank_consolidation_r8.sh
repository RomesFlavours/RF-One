#!/bin/bash
set -euo pipefail
SITE='https://q5pnyrdr6h.us-east-1.awsapprunner.com'

CODE=$(curl -sS --connect-timeout 8 --max-time 25 -o /tmp/bank-health -w '%{http_code}' "$SITE/health")
echo "BANK_CONSOLIDATION_HEALTH $CODE"
test "$CODE" = 200

CODE=$(curl -sS --connect-timeout 8 --max-time 25 -o /tmp/bank-r8.js -w '%{http_code}' "$SITE/static/js/bank-movements.js?release=consolidation-r8")
echo "BANK_CONSOLIDATION_JS $CODE"
test "$CODE" = 200
grep -q "'Consolidati'" /tmp/bank-r8.js
grep -q 'consolidationDialog' /tmp/bank-r8.js
if grep -q "confirmDialog" /tmp/bank-r8.js; then
 echo "LEGACY_DIALOG_STILL_EXPOSED"
 exit 1
fi
echo "BANK_CONSOLIDATION_UI_STATIC_PASS"

CODE=$(curl -sS --connect-timeout 8 --max-time 25 -o /dev/null -w '%{http_code}' "$SITE/bank/movimenti")
echo "BANK_CONSOLIDATION_LOGIN_GUARD $CODE"
test "$CODE" = 302

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMG="$REG/rfone-staging-foundation-web:bank-consolidation-20261225-r8"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMG" >/dev/null
aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-consolidation-snapshot-20261225.sqlite3 /tmp/stage-archive.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/240a6b3de2836ae3d6ccae0a7090f5b9ec837a18/03%20Software/Infrastructure/staging/test_bank_consolidated_export_real_data.py -o /tmp/consolidation-export-test.py
docker run --rm --entrypoint python \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/staging-copy.sqlite3' \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -v /tmp/stage-archive.sqlite3:/tmp/staging-copy.sqlite3:ro \
 -v /tmp/consolidation-export-test.py:/tmp/test.py:ro \
 "$IMG" /tmp/test.py /tmp/staging-copy.sqlite3
rm -f /tmp/stage-archive.sqlite3
echo "BANK_CONSOLIDATION_R8_LIVE_AND_EXPORT_PASS"
