#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:a3bff70f00cbc39f184a668b2429a038ff58f1eca4b0097fab6b4d18f2251866"
TARGET="$REG/rfone-bank:bank-r14-production-20261226-r1"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/eab7bc1e57682145c5e4aa776025f8731a991abd/03%20Software/Infrastructure/Bank%20Production'
WD=/tmp/rfone-bank-production-build
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/production_bank_server.py" -o "$WD/production_bank_server.py"
curl -fsSL "$ROOT/production_bank_sso.py" -o "$WD/production_bank_sso.py"
curl -fsSL "$ROOT/test_production_bank_sso.py" -o "$WD/test_sso.py"

python3 -m py_compile "$WD/production_bank_server.py" "$WD/production_bank_sso.py"
python3 - <<'PY'
from pathlib import Path
s=Path('/tmp/rfone-bank-production-build/production_bank_server.py').read_text()
assert 'allowed_username' not in s and 'BANK_STAGING_STATE_BUCKET' not in s
assert 'RFONE_LOCAL_ENV_KIND="PRODUCTION"' in s
assert 'bank_production_issued_at' in s
assert 'production_bank_sso as sso' in s
assert 'if request.method != "POST":' in s
assert 'S3StateStore' in s and 'IfMatch=if_match' in s
assert 'state["etag"] = store.save(snap, state["etag"])' in s
print('BANK_PRODUCTION_SERVER_STATIC_AUDIT_PASS')
PY

cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:a3bff70f00cbc39f184a668b2429a038ff58f1eca4b0097fab6b4d18f2251866
COPY ["production_bank_server.py", "/srv/bank/production_bank_server.py"]
COPY ["production_bank_sso.py", "/srv/bank/production_bank_sso.py"]
CMD ["python", "/srv/bank/production_bank_server.py"]
DOCKER

docker build -t "$TARGET" "$WD"

docker run --rm --entrypoint python -e 'PYTHONPATH=/srv/bank' \
 -v "$WD/test_sso.py:/tmp/test_sso.py:ro" \
 "$TARGET" /tmp/test_sso.py

aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-prod-sqlite-integrity-test-20261226.sqlite3 "$WD/state-for-check.sqlite3" >/dev/null
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank' \
 -v "$WD/state-for-check.sqlite3:/tmp/bank.sqlite3:ro" \
 "$TARGET" -c "from pathlib import Path;from production_bank_server import check_database; x=check_database(Path('/tmp/bank.sqlite3')); assert x['financial_transactions']==3299;print('BANK_PRODUCTION_INITIAL_DATA_PASS',x['financial_transactions'])"
rm -f "$WD/state-for-check.sqlite3"
docker push "$TARGET"
echo 'BANK_PRODUCTION_IMAGE_TEST_AND_PUSH_SUCCEEDED'
