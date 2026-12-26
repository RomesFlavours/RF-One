#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:6e9dc4ff9a9f2a2bb8e6d7e144e40f67b9e93a8ee281163f734eefc44095e9af"
TARGET="$REG/rfone-staging-foundation-web:bank-world-same-origin-20261226-r5"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/41e9d19398283de3930183e7b7b98f3cf4b9b0f8/03%20Software/Infrastructure/Bank%20Unified%20UI'
WD=/tmp/rf1w-bank-proxy-rebased-r5
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/patch_staging_world_proxy.py" -o "$WD/patch.py"
curl -fsSL "$ROOT/bank_origin_proxy.py" -o "$WD/bank_origin_proxy.py"
curl -fsSL "$ROOT/test_bank_origin_proxy.py" -o "$WD/test_proxy.py"
docker create --name rf1w-current-source "$BASE" >/dev/null
docker cp 'rf1w-current-source:/app/RF-One Web/stage_world_bank.py' "$WD/stage_world_before.py"
docker rm rf1w-current-source >/dev/null
python3 "$WD/patch.py" "$WD/stage_world_before.py" "$WD/stage_world_bank.py"
python3 -m py_compile "$WD/stage_world_bank.py" "$WD/bank_origin_proxy.py"
cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:6e9dc4ff9a9f2a2bb8e6d7e144e40f67b9e93a8ee281163f734eefc44095e9af
COPY ["stage_world_bank.py", "/app/RF-One Web/stage_world_bank.py"]
COPY ["bank_origin_proxy.py", "/app/RF-One Web/bank_origin_proxy.py"]
DOCKER
docker build -t "$TARGET" "$WD" >/dev/null
docker run --rm --entrypoint python -e 'PYTHONPATH=/app/RF-One Web' \
 -v "$WD/test_proxy.py:/tmp/test_proxy.py:ro" "$TARGET" /tmp/test_proxy.py
echo RF1W_BANK_REBASED_PROXY_TEST_PASS
docker push "$TARGET" >/dev/null
echo RF1W_BANK_REBASED_PROXY_PUSH_PASS
