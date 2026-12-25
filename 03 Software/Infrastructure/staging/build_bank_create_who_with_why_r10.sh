#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:f213357e69b8ec237e40541f6fe61c3d7e1dc20f38a23fd50bda8526eb4ecbcc"
TARGET="$REG/rfone-staging-foundation-web:bank-create-who-why-20261225-r10"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/285c80042b7113c9a51680a3bc00e786efea5af3/03%20Software'
WD=/tmp/bank-create-who-why-r10

mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/Infrastructure/staging/patch_bank_create_who_with_why.py" -o "$WD/patch.py"
curl -fsSL "$ROOT/Infrastructure/staging/test_bank_atomic_new_who_why.py" -o "$WD/test_atomic.py"

docker create --name bank-who-r9-source "$BASE" >/dev/null
docker cp "bank-who-r9-source:/srv/bank/app/RF-One Web/bank_movements.py" "$WD/bank_movements_original.py"
docker cp "bank-who-r9-source:/srv/bank/app/RF-One Web/templates/bank_movements.html" "$WD/bank_movements_original.html"
docker cp "bank-who-r9-source:/srv/bank/app/RF-One Web/static/js/bank-movements.js" "$WD/bank-movements-original.js"
docker rm bank-who-r9-source >/dev/null

python3 "$WD/patch.py" \
 "$WD/bank_movements_original.py" "$WD/bank_movements.py" \
 "$WD/bank_movements_original.html" "$WD/bank_movements.html" \
 "$WD/bank-movements-original.js" "$WD/bank-movements.js"
python3 -m py_compile "$WD/patch.py" "$WD/bank_movements.py"
node --check "$WD/bank-movements.js"

python3 - <<'PY'
from pathlib import Path
d=Path('/tmp/bank-create-who-why-r10')
p=(d/'bank_movements.py').read_text()
h=(d/'bank_movements.html').read_text()
j=(d/'bank-movements.js').read_text()
assert "if payload.get('action') == 'create_who_and_assign':" in p
assert "manual_reconciliation.create_who(db,name=name)" in p
assert "transaction_reason_id=why_id" in p
assert "result=save(db,{" in p
assert 'id="newWhoDialog"' in h and 'id="newWhoWhy"' in h
assert "new MutationObserver(" in j and 'createWhoInline' in j
assert 'newWhoTarget=row' in j and 'saveNewWhoWithWhy' in j
assert 'consolidationDialog' in j and 'detail-header' in j
print('BANK_CREATE_WHO_WITH_WHY_STATIC_PASS')
PY

cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:f213357e69b8ec237e40541f6fe61c3d7e1dc20f38a23fd50bda8526eb4ecbcc
COPY ["bank_movements.py", "/srv/bank/app/RF-One Web/bank_movements.py"]
COPY ["bank_movements.html", "/srv/bank/app/RF-One Web/templates/bank_movements.html"]
COPY ["bank-movements.js", "/srv/bank/app/RF-One Web/static/js/bank-movements.js"]
DOCKER

docker build -t "$TARGET" "$WD"
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/state.sqlite3' \
 "$TARGET" -c "import bank_movements;print('BANK_CREATE_WHO_WITH_WHY_IMPORT_PASS')"

aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-atomic-who-why-snapshot-20261225.sqlite3 "$WD/staging.sqlite3" >/dev/null
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/staging.sqlite3' \
 -v "$WD/staging.sqlite3:/tmp/staging.sqlite3:ro" \
 -v "$WD/test_atomic.py:/tmp/test_atomic.py:ro" \
 "$TARGET" /tmp/test_atomic.py /tmp/staging.sqlite3
rm -f "$WD/staging.sqlite3"

echo 'BANK_CREATE_WHO_WITH_WHY_REAL_DATA_TEST_PASS'
docker push "$TARGET"
echo 'BANK_CREATE_WHO_WITH_WHY_R10_PUSH_PASS'
