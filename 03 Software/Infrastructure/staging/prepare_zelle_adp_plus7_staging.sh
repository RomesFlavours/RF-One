#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMG="$REG/rfone-staging-foundation-web:bank-zelle-adp-plus7-20261226-r12"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/fb1ce839bb5d9a685cc527f68b165152c0602793/03%20Software'
BUCKET='rfone-staging-build-418674484214-us-east-1'
WD=/tmp/rfbank-zelle-pay-offline
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$IMG" >/dev/null
aws s3 cp "s3://$BUCKET/source/zelle-pay-adp-audit-20261226.sqlite3" "$WD/staging-before.sqlite3" >/dev/null
curl -fsSL "$ROOT/Infrastructure/staging/apply_zelle_adp_plus7_offline.py" -o "$WD/apply.py"
chmod 777 "$WD"
chmod 666 "$WD/staging-before.sqlite3"
docker run --rm --user 0:0 --entrypoint python \
  -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store:/srv/bank/app/RF-One Web' \
  -e 'RFONE_DATABASE_URL=sqlite:////tmp/stage/staging-before.sqlite3' \
  -v "$WD:/tmp/stage:rw" \
  "$IMG" /tmp/stage/apply.py /tmp/stage/staging-before.sqlite3 /tmp/stage/staging-after.sqlite3
aws s3 cp "$WD/staging-after.sqlite3" "s3://$BUCKET/source/zelle-pay-adp-patched-20261226.sqlite3" --sse AES256 >/dev/null
rm -f "$WD/staging-before.sqlite3" "$WD/staging-after.sqlite3"
echo 'BANK_ZELLE_ADP_PATCH_COPY_READY'
