#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMG="$REG/rfone-web:bank-r14-production-bridge-20261226"
BASE='https://raw.githubusercontent.com/RomesFlavours/RF-One/3befe591f9981f28b1b1c40cb8738bbfb882d394/03%20Software/Infrastructure/Bank%20Production'
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMG" >/dev/null
aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-prod-sqlite-integrity-test-20261226.sqlite3 /tmp/bridge-copy.sqlite3 >/dev/null
curl -fsSL "$BASE/test_production_web_bridge_e2e.py" -o /tmp/test-bridge.py
docker run --rm --user 0:0 --entrypoint python \
 -e 'PYTHONPATH=/app/RF-One Web:/app/RF-One Data Store' \
 -e 'RFONE_WEB_TEST_SECRET_KEY=synthetic-production-test-bridge-secret-2026' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/bridge.sqlite3' \
 -v /tmp/bridge-copy.sqlite3:/tmp/bridge.sqlite3:rw \
 -v /tmp/test-bridge.py:/tmp/test-bridge.py:ro \
 "$IMG" /tmp/test-bridge.py /tmp/bridge.sqlite3
rm -f /tmp/bridge-copy.sqlite3
echo RFONE_WEB_BRIDGE_E2E_TEST_COMPLETED
