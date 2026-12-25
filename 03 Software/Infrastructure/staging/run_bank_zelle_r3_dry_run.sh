#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMG="$REG/rfone-staging-foundation-web:bank-zelle-dynamic-20261225-r3"
B=rfone-staging-build-418674484214-us-east-1
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMG" >/dev/null
aws s3 cp "s3://$B/source/bank-zelle-dynamic-dry-run-20261225.sqlite3" /tmp/bank-zelle-snapshot.sqlite3 >/dev/null
aws s3 cp "s3://$B/source/bank-zelle-historic-evidence-20261225.json" /tmp/bank-zelle-historical.json >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/f2500a8a4df51d31ddb565e3a537c01d7f6a7d16/03%20Software/Infrastructure/staging/test_zelle_dynamic_why_staging.py -o /tmp/test_zelle_r3.py
docker run --rm -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store' --entrypoint python -v /tmp/bank-zelle-snapshot.sqlite3:/tmp/snapshot.sqlite3:ro -v /tmp/bank-zelle-historical.json:/tmp/history.json:ro -v /tmp/test_zelle_r3.py:/tmp/test.py:ro "$IMG" /tmp/test.py /tmp/snapshot.sqlite3 /tmp/history.json
rm -f /tmp/bank-zelle-snapshot.sqlite3 /tmp/bank-zelle-historical.json
echo 'BANK_ZELLE_IN_MEMORY_COLLAUDO_PASS'
