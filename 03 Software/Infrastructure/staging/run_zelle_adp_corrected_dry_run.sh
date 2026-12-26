#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMG="$REG/rfone-staging-foundation-web:bank-zelle-adp-plus7-20261226-r12"
B=rfone-staging-build-418674484214-us-east-1

aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMG" >/dev/null
aws s3 cp "s3://$B/source/zelle-pay-adp-audit-20261226.sqlite3" /tmp/zelle-adp-test-state.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/3c67888ae43aae3076bafb7d3f8b5a9142def5e5/03%20Software/Infrastructure/staging/test_zelle_adp_plus7_staging.py -o /tmp/zelle-adp-corrected-test.py
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store:/srv/bank/app/RF-One Web' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/state.sqlite3' \
 -v /tmp/zelle-adp-test-state.sqlite3:/tmp/state.sqlite3:ro \
 -v /tmp/zelle-adp-corrected-test.py:/tmp/test.py:ro \
 "$IMG" /tmp/test.py /tmp/state.sqlite3
rm -f /tmp/zelle-adp-test-state.sqlite3
echo 'BANK_ZELLE_ADP_CORRECTED_TEST_PASS'
