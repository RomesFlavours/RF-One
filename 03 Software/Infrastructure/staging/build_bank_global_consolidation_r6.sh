#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:1a4c303087ef73aa59a5477640c0e2ff7f475505631e14b084af558ce97da889"
TARGET="$REG/rfone-staging-foundation-web:bank-consolidation-20261225-r6"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/447f3c2797c23ce388e73ab633f47324451f4b21/03%20Software'
DIR=/tmp/bank-consolidation-r6

mkdir -p "$DIR"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/Infrastructure/staging/patch_bank_global_consolidation.py" -o "$DIR/patch.py"
curl -fsSL "$ROOT/Infrastructure/staging/test_bank_consolidation_staging.py" -o "$DIR/test_staging.py"
curl -fsSL "$ROOT/RF-One%20Web/bank_consolidation.py" -o "$DIR/bank_consolidation.py"
curl -fsSL "$ROOT/RF-One%20Web/test_bank_global_consolidation.py" -o "$DIR/test_unit.py"

docker create --name consolidation-r5-source "$BASE" >/dev/null
docker cp "consolidation-r5-source:/srv/bank/app/RF-One Web/bank_movements.py" "$DIR/bank_movements_old.py"
docker cp "consolidation-r5-source:/srv/bank/app/RF-One Web/static/js/bank-movements.js" "$DIR/bank-movements-old.js"
docker cp "consolidation-r5-source:/srv/bank/app/RF-One Web/templates/bank_movements.html" "$DIR/bank_movements_old.html"
docker rm consolidation-r5-source >/dev/null

python3 "$DIR/patch.py" \
 "$DIR/bank_movements_old.py" "$DIR/bank_movements.py" \
 "$DIR/bank-movements-old.js" "$DIR/bank-movements.js" \
 "$DIR/bank_movements_old.html" "$DIR/bank_movements.html"
python3 -m py_compile "$DIR/patch.py" "$DIR/bank_consolidation.py" "$DIR/bank_movements.py"
if command -v node >/dev/null 2>&1; then
 node --check "$DIR/bank-movements.js"
 echo "BANK_CONSOLIDATION_JS_SYNTAX_PASS"
else
 echo "BANK_CONSOLIDATION_NODE_NOT_AVAILABLE"
fi

cat > "$DIR/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:1a4c303087ef73aa59a5477640c0e2ff7f475505631e14b084af558ce97da889
COPY ["bank_movements.py", "/srv/bank/app/RF-One Web/bank_movements.py"]
COPY ["bank_consolidation.py", "/srv/bank/app/RF-One Web/bank_consolidation.py"]
COPY ["bank-movements.js", "/srv/bank/app/RF-One Web/static/js/bank-movements.js"]
COPY ["bank_movements.html", "/srv/bank/app/RF-One Web/templates/bank_movements.html"]
DOCKER

docker build -t "$TARGET" "$DIR"

docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -v "$DIR/test_unit.py:/tmp/test_unit.py:ro" \
 "$TARGET" /tmp/test_unit.py

aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-consolidation-snapshot-20261225.sqlite3 "$DIR/staging.sqlite3" >/dev/null
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -e 'RFONE_DATABASE_URL=sqlite:////tmp/state.sqlite3' \
 -v "$DIR/staging.sqlite3:/tmp/state.sqlite3:ro" \
 -v "$DIR/test_staging.py:/tmp/test_staging.py:ro" \
 "$TARGET" /tmp/test_staging.py /tmp/state.sqlite3

rm -f "$DIR/staging.sqlite3"
echo "BANK_CONSOLIDATION_INTEGRATION_PASS"
docker push "$TARGET"
echo "BANK_CONSOLIDATION_IMAGE_PUSH_OK"
