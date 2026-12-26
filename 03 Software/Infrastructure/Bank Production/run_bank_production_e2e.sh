#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMG="$REG/rfone-bank:bank-r14-production-20261226-r1"
B=rfone-staging-build-418674484214-us-east-1
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/7c1cf0e8a279182141aafddf0757999f76e21d7d/03%20Software/Infrastructure/Bank%20Production'
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMG" >/dev/null
aws s3 cp "s3://$B/source/bank-prod-sqlite-integrity-test-20261226.sqlite3" /tmp/bank-fixture.sqlite3 >/dev/null
curl -fsSL "$ROOT/test_production_bank_e2e.py" -o /tmp/testbank.py
docker run --rm --entrypoint python -e 'PYTHONPATH=/srv/bank' \
 -v /tmp/bank-fixture.sqlite3:/tmp/data.sqlite3:ro -v /tmp/testbank.py:/tmp/testbank.py:ro \
 "$IMG" /tmp/testbank.py /tmp/data.sqlite3
rm -f /tmp/bank-fixture.sqlite3
echo BANK_PRODUCTION_E2E_TEST_COMPLETE
