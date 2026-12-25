#!/bin/bash
set -euo pipefail
B=rfone-staging-build-418674484214-us-east-1
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMG="$REG/rfone-staging-foundation-web:bank-zelle-dynamic-20261225-r3"
WD=/tmp/staged-zelle-patch
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMG" >/dev/null
aws s3 cp "s3://$B/source/bank-zelle-dynamic-dry-run-20261225.sqlite3" "$WD/state.sqlite3" >/dev/null
aws s3 cp "s3://$B/source/bank-zelle-historic-evidence-20261225.json" "$WD/history.json" >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/9592bb3841ba5cd727e5e0f93de175f0763f8511/03%20Software/Infrastructure/staging/apply_zelle_dynamic_to_copy.py -o "$WD/apply.py"
docker run --rm --user 0:0 -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store' --entrypoint python -v "$WD:/tmp/bank-patch" "$IMG" /tmp/bank-patch/apply.py /tmp/bank-patch/state.sqlite3 /tmp/bank-patch/history.json
aws s3 cp "$WD/state.sqlite3" "s3://$B/source/bank-zelle-dynamic-r3-patched-20261225.sqlite3" --sse AES256 >/dev/null
rm -f "$WD/state.sqlite3" "$WD/history.json"
echo BANK_ZELLE_STAGING_PATCH_SOURCE_READY
