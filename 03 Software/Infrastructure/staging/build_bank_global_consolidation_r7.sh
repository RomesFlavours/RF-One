#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:7618c6613f7025c7d2b12f6e797c15464493dd51a60d5b2c9f4028085dfa9876"
TARGET="$REG/rfone-staging-foundation-web:bank-consolidation-20261225-r7"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/edf71295923d70809cb1cfd9cf65ba8e3a343dc3/03%20Software'
DIR=/tmp/bank-consolidation-r7

mkdir -p "$DIR"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/Infrastructure/staging/patch_bank_consolidation_export_and_legacy.py" -o "$DIR/patch.py"
curl -fsSL "$ROOT/RF-One%20Data%20Store/rfone_data_store/bank_reconciliation/consolidation_export.py" -o "$DIR/consolidation_export.py"
curl -fsSL "$ROOT/RF-One%20Web/test_bank_global_consolidation.py" -o "$DIR/test_unit.py"
curl -fsSL "$ROOT/RF-One%20Web/test_bank_legacy_confirmation_disabled.py" -o "$DIR/test_legacy.py"
curl -fsSL "$ROOT/Infrastructure/staging/test_bank_consolidation_staging.py" -o "$DIR/test_staging.py"

docker create --name consolidation-r6-original "$BASE" >/dev/null
docker cp "consolidation-r6-original:/srv/bank/app/RF-One Web/bank_movements.py" "$DIR/bank_movements_before.py"
docker cp "consolidation-r6-original:/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/reconciliation_status.py" "$DIR/reconciliation_status_before.py"
docker cp "consolidation-r6-original:/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/export.py" "$DIR/export_before.py"
docker rm consolidation-r6-original >/dev/null

python3 "$DIR/patch.py" \
  "$DIR/bank_movements_before.py" "$DIR/bank_movements.py" \
  "$DIR/reconciliation_status_before.py" "$DIR/reconciliation_status.py" \
  "$DIR/export_before.py" "$DIR/export.py"
python3 -m py_compile "$DIR/bank_movements.py" "$DIR/reconciliation_status.py" \
  "$DIR/export.py" "$DIR/consolidation_export.py"

cat > "$DIR/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:7618c6613f7025c7d2b12f6e797c15464493dd51a60d5b2c9f4028085dfa9876
COPY ["bank_movements.py", "/srv/bank/app/RF-One Web/bank_movements.py"]
COPY ["reconciliation_status.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/reconciliation_status.py"]
COPY ["export.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/export.py"]
COPY ["consolidation_export.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/consolidation_export.py"]
DOCKER

docker build -t "$TARGET" "$DIR"
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 "$TARGET" -m py_compile '/srv/bank/app/RF-One Web/bank_movements.py'
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 "$TARGET" -c "from rfone_data_store.bank_reconciliation import export,reconciliation_status,consolidation_export;print('BANK_CONSOLIDATION_EXPORT_IMPORTS_PASS')"
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 "$TARGET" /tmp/nonexistent_script.py 2>/dev/null && exit 1 || true
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -v "$DIR/test_unit.py:/tmp/test_unit.py:ro" \
 "$TARGET" /tmp/test_unit.py
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/bank-test.db' \
 -v "$DIR/test_legacy.py:/tmp/test_legacy.py:ro" \
 "$TARGET" /tmp/test_legacy.py

aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-consolidation-snapshot-20261225.sqlite3 "$DIR/staging.sqlite3" >/dev/null
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/state.sqlite3' \
 -v "$DIR/staging.sqlite3:/tmp/state.sqlite3:ro" \
 -v "$DIR/test_staging.py:/tmp/test_staging.py:ro" \
 "$TARGET" /tmp/test_staging.py /tmp/state.sqlite3

rm -f "$DIR/staging.sqlite3"
echo "BANK_CONSOLIDATION_R7_ALL_TESTS_PASS"
docker push "$TARGET"
echo "BANK_CONSOLIDATION_R7_PUSH_OK"
