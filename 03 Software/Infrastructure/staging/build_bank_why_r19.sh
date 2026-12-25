#!/bin/bash
set -euo pipefail
REG='418674484214.dkr.ecr.us-east-1.amazonaws.com'
REPO="$REG/rfone-staging-foundation-web"
BASE="$REPO@sha256:e558d1d013a532e5f13acab058a81a464e11bb57a9b7008f8b8bf51084807c4e"
TARGET="$REPO:bank-why-learn-20261225-r19"
SRC='https://raw.githubusercontent.com/RomesFlavours/RF-One/4819c9a16cf4476ad17d2de17898c7d40d52fe91/03%20Software'
WD=/tmp/bank-why-r19
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG"
docker pull "$BASE"
curl -fsSL "$SRC/Infrastructure/staging/patch_live_why_learning.py" -o "$WD/patch.py"
curl -fsSL "$SRC/RF-One%20Data%20Store/rfone_data_store/bank_reconciliation/vendor_why_proposals.py" -o "$WD/vendor_why_proposals.py"
curl -fsSL "$SRC/RF-One%20Data%20Store/test_bank_vendor_why_proposals.py" -o "$WD/test_vendor.py"
curl -fsSL "$SRC/Infrastructure/staging/test_bank_why_staging_dry_run.py" -o "$WD/dry_run.py"
docker create --name bank-r18-origin "$BASE" >/dev/null
docker cp 'bank-r18-origin:/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/recognition.py' "$WD/recognition-before.py"
docker rm bank-r18-origin >/dev/null
python3 "$WD/patch.py" "$WD/recognition-before.py" "$WD/recognition.py"
python3 -m py_compile "$WD/recognition.py" "$WD/vendor_why_proposals.py"
cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:e558d1d013a532e5f13acab058a81a464e11bb57a9b7008f8b8bf51084807c4e
COPY ["recognition.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/recognition.py"]
COPY ["vendor_why_proposals.py", "/srv/bank/app/RF-One Data Store/rfone_data_store/bank_reconciliation/vendor_why_proposals.py"]
DOCKER
docker build -t "$TARGET" "$WD"
docker run --rm -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store' --entrypoint python -v "$WD/test_vendor.py:/tmp/test_vendor.py:ro" "$TARGET" -c "import runpy; a=runpy.run_path('/tmp/test_vendor.py'); [a[k]() for k in a if k.startswith('test_')]; print('BANK_VENDOR_HELPER_TESTS_PASS')"
aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/rfbank-why-audit-20261225.sqlite3 "$WD/snapshot.sqlite3" >/dev/null
mkdir -p "$WD/disposable"
cp "$WD/snapshot.sqlite3" "$WD/disposable/state.sqlite3"
# The local temporary file is intentionally writable solely for the rollback-only
# integration test, even when the production image uses an unprivileged UID.
chmod 777 "$WD/disposable"
chmod 666 "$WD/disposable/state.sqlite3"
docker run --rm --user 0:0 -e 'PYTHONPATH=/srv/bank/app/RF-One Data Store' --entrypoint python -v "$WD/disposable:/tmp/audit-db" -v "$WD/dry_run.py:/tmp/dry_run.py:ro" "$TARGET" /tmp/dry_run.py /tmp/audit-db/state.sqlite3
rm -f "$WD/snapshot.sqlite3" "$WD/disposable/state.sqlite3"
echo 'BANK_WHY_R19_SAFE_TESTS_PASS'
docker push "$TARGET"
echo 'BANK_WHY_R19_PUSH_OK'
