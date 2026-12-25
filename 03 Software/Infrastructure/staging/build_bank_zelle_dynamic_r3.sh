#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
REPO="$REG/rfone-staging-foundation-web"
BASE="$REPO@sha256:9c3fe4986d6f1ab37f26aead04a93f1cf00321b49088aa0b7d6f9b5d5bed836a"
TARGET="$REPO:bank-zelle-dynamic-20261225-r3"
SRC='https://raw.githubusercontent.com/RomesFlavours/RF-One/4b2872af408cd81242d29cb92a9211a4b88dcba0/03%20Software'
WD=/tmp/zelle-r3
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$SRC/Infrastructure/staging/patch_bank_zelle_dynamic_why.py" -o "$WD/patch.py"
curl -fsSL "$SRC/RF-One%20Data%20Store/rfone_data_store/bank_reconciliation/dynamic_why.py" -o "$WD/dynamic_why.py"
curl -fsSL "$SRC/RF-One%20Data%20Store/rfone_data_store/bank_reconciliation/historical_purpose_import.py" -o "$WD/historical_purpose_import.py"
curl -fsSL "$SRC/RF-One%20Data%20Store/test_bank_dynamic_why.py" -o "$WD/test_bank_dynamic_why.py"
docker create --name zelle-r2-original "$BASE" >/dev/null
docker cp 'zelle-r2-original:/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/recognition.py' "$WD/recognition_old.py"
docker rm zelle-r2-original >/dev/null
python3 "$WD/patch.py" "$WD/recognition_old.py" "$WD/recognition.py"
python3 -m py_compile "$WD/recognition.py" "$WD/dynamic_why.py" "$WD/historical_purpose_import.py"
cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:9c3fe4986d6f1ab37f26aead04a93f1cf00321b49088aa0b7d6f9b5d5bed836a
COPY ["recognition.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/recognition.py"]
COPY ["dynamic_why.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/dynamic_why.py"]
COPY ["historical_purpose_import.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/historical_purpose_import.py"]
DOCKER
docker build -t "$TARGET" "$WD"
docker run --rm -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store' --entrypoint python -v "$WD/test_bank_dynamic_why.py:/tmp/test_dynamic.py:ro" "$TARGET" /tmp/test_dynamic.py
echo 'BANK_ZELLE_R3_UNIT_PASS'
docker push "$TARGET"
echo 'BANK_ZELLE_R3_PUSH_OK'
