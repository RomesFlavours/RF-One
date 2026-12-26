#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:c7ad29d928b7cada24849cb5588c74e9dcd1e59ddfaa8928d7de0d8896352113"
TARGET="$REG/rfone-staging-foundation-web:bank-zelle-adp-plus7-20261226-r12"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/567d82d08d22037211072f4d006349f296b16899/03%20Software"
WD=/tmp/bank-zelle-adp-r12
mkdir -p "$WD"

aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/Infrastructure/staging/patch_zelle_pay_adp_plus7.py" -o "$WD/patch.py"
curl -fsSL "$ROOT/Infrastructure/staging/test_zelle_adp_plus7_staging.py" -o "$WD/test_in_memory.py"
curl -fsSL "$ROOT/RF-One%20Data%20Store/rfone_data_store/bank_reconciliation/zelle_adp_plus7.py" -o "$WD/zelle_adp_plus7.py"
curl -fsSL "$ROOT/RF-One%20Data%20Store/rfone_data_store/bank_reconciliation/zelle_adp_purpose_data.py" -o "$WD/zelle_adp_purpose_data.py"
curl -fsSL "$ROOT/RF-One%20Data%20Store/test_zelle_adp_plus7.py" -o "$WD/test_unit.py"

docker create --name bank-r11-zelle-origin "$BASE" >/dev/null
docker cp "bank-r11-zelle-origin:/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/recognition.py" "$WD/recognition-before.py"
docker rm bank-r11-zelle-origin >/dev/null
python3 "$WD/patch.py" "$WD/recognition-before.py" "$WD/recognition.py"
python3 -m py_compile "$WD/recognition.py" "$WD/zelle_adp_plus7.py" "$WD/zelle_adp_purpose_data.py"

cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:c7ad29d928b7cada24849cb5588c74e9dcd1e59ddfaa8928d7de0d8896352113
COPY ["recognition.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/recognition.py"]
COPY ["zelle_adp_plus7.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/zelle_adp_plus7.py"]
COPY ["zelle_adp_purpose_data.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/zelle_adp_purpose_data.py"]
DOCKER
docker build -t "$TARGET" "$WD"

docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store' \
 -v "$WD/test_unit.py:/tmp/zelle-unit.py:ro" \
 "$TARGET" /tmp/zelle-unit.py

aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/zelle-pay-adp-audit-20261226.sqlite3 "$WD/stage.sqlite3" >/dev/null
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store:/srv/bank/app/RF-One Web' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/staging.sqlite3' \
 -v "$WD/stage.sqlite3:/tmp/staging.sqlite3:ro" \
 -v "$WD/test_in_memory.py:/tmp/zelle-integration.py:ro" \
 "$TARGET" /tmp/zelle-integration.py /tmp/staging.sqlite3
rm -f "$WD/stage.sqlite3"
echo 'BANK_ZELLE_ADP_PLUS7_TESTS_PASS'
docker push "$TARGET"
echo 'BANK_ZELLE_ADP_PLUS7_PUSH_OK'
