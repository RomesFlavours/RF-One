#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMAGE="$REG/rfone-staging-foundation-web:bank-why-ai-search-20261226-r14"
BUCKET=rfone-staging-build-418674484214-us-east-1
WD=/tmp/bank-why-ai-http-contract
mkdir -p "$WD"

aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMAGE" >/dev/null
aws s3 cp "s3://$BUCKET/source/bank-why-ai-catalog-audit-20261226.sqlite3" "$WD/state.sqlite3" >/dev/null
curl -fsSL \
 'https://raw.githubusercontent.com/RomesFlavours/RF-One/82e3b2694a7db06a2ea8ba5f8513f1bef4a36c0e/03%20Software/Infrastructure/staging/test_bank_why_ai_http_staging.py' \
 -o "$WD/test.py"

docker run --rm --entrypoint python \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/whytest/state.sqlite3' \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -v "$WD/state.sqlite3:/tmp/whytest/state.sqlite3:ro" \
 -v "$WD/test.py:/tmp/whytest/test.py:ro" \
 "$IMAGE" /tmp/whytest/test.py

rm -f "$WD/state.sqlite3"
echo 'BANK_WHY_AI_HTTP_STAGING_TEST_DONE'
