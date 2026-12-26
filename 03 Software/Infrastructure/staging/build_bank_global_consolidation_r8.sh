#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:f998361b2edbc2b33d6c35d5f8239c2e2c8984115545807e13d91c759b97f932"
TARGET="$REG/rfone-staging-foundation-web:bank-consolidation-20261225-r8"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/47f7af1d192b6cac46427bfd89778a1ef845c083/03%20Software'
WD=/tmp/bank-consolidation-r8

mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/RF-One%20Data%20Store/rfone_data_store/bank_reconciliation/consolidation_export.py" -o "$WD/consolidation_export.py"
curl -fsSL "$ROOT/RF-One%20Web/test_bank_global_consolidation.py" -o "$WD/test_unit.py"
curl -fsSL "$ROOT/RF-One%20Web/test_bank_legacy_confirmation_disabled.py" -o "$WD/test_legacy.py"
curl -fsSL "$ROOT/Infrastructure/staging/test_bank_consolidation_staging.py" -o "$WD/test_staging.py"

python3 -m py_compile "$WD/consolidation_export.py"

cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:f998361b2edbc2b33d6c35d5f8239c2e2c8984115545807e13d91c759b97f932
COPY ["consolidation_export.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/consolidation_export.py"]
DOCKER

docker build -t "$TARGET" "$WD"
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -v "$WD/test_unit.py:/tmp/test_unit.py:ro" \
 "$TARGET" /tmp/test_unit.py
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/bank-test.db' \
 -v "$WD/test_legacy.py:/tmp/test_legacy.py:ro" \
 "$TARGET" /tmp/test_legacy.py

aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-consolidation-snapshot-20261225.sqlite3 "$WD/staging.sqlite3" >/dev/null
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/state.sqlite3' \
 -v "$WD/staging.sqlite3:/tmp/state.sqlite3:ro" \
 -v "$WD/test_staging.py:/tmp/test_staging.py:ro" \
 "$TARGET" /tmp/test_staging.py /tmp/state.sqlite3

rm -f "$WD/staging.sqlite3"
echo "BANK_CONSOLIDATION_R8_ALL_TESTS_PASS"
docker push "$TARGET"
echo "BANK_CONSOLIDATION_R8_PUSH_OK"
