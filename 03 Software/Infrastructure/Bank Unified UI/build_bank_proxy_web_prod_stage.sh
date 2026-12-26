#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
WEB_BASE="$REG/rfone-web@sha256:f12e9f107328050096e79d4c6d9510253ef02f0266ebd1b9774248346e7b7c63"
STAGE_WORLD_BASE="$REG/rfone-staging-foundation-web@sha256:e85a2827e9ddbc4f106b772b6eecb833f03b3d0ab9bcc005d6f85ec9d64d834f"
WEB_TARGET="$REG/rfone-web:bank-r14-same-origin-20261226-r2"
STAGE_TARGET="$REG/rfone-staging-foundation-web:bank-world-same-origin-20261226-r3"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/fix/bank-r14-unified-shell-proxy-20261226/03%20Software/Infrastructure/Bank%20Unified%20UI'
WD=/tmp/rfbank-origin-proxy
mkdir -p "$WD"

aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$WEB_BASE" >/dev/null
docker pull "$STAGE_WORLD_BASE" >/dev/null
for name in bank_origin_proxy.py patch_production_web_proxy.py patch_staging_world_proxy.py test_bank_origin_proxy.py; do
  curl -fsSL "$ROOT/$name" -o "$WD/$name"
done

docker create --name bank-web-origin-source "$WEB_BASE" >/dev/null
docker cp "bank-web-origin-source:/app/RF-One Web/app.py" "$WD/web_before.py"
docker rm bank-web-origin-source >/dev/null
docker create --name bank-staging-world-origin "$STAGE_WORLD_BASE" >/dev/null
docker cp "bank-staging-world-origin:/app/RF-One Web/stage_world_bank.py" "$WD/stage_world_before.py"
docker rm bank-staging-world-origin >/dev/null

python3 "$WD/patch_production_web_proxy.py" "$WD/web_before.py" "$WD/app.py"
python3 "$WD/patch_staging_world_proxy.py" "$WD/stage_world_before.py" "$WD/stage_world_bank.py"
python3 -m py_compile "$WD/bank_origin_proxy.py" "$WD/app.py" "$WD/stage_world_bank.py"
python3 - <<'PY'
from pathlib import Path
p=Path('/tmp/rfbank-origin-proxy')
old=(p/'web_before.py').read_text()
new=(p/'app.py').read_text()
assert "bank_origin_proxy as _bank_proxy" in new
assert "def _bank_same_origin_20261226" in new
assert "/bank/launch" in new
assert "bank_proxy.forward_bank" in (p/'stage_world_bank.py').read_text()
for term in ["register_compensation_routes(", "register_organizational_responsibility_routes(", "register_tips_validation_routes("]:
    assert old.count(term)==new.count(term),term
assert "rfone_production_bank" in new
assert "rf1world_bank" in (p/'stage_world_bank.py').read_text()
print("BANK_PROD_AND_STAGE_WORLD_PROXY_STATIC_PASS")
PY

cat > "$WD/Dockerfile.prod" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-web@sha256:f12e9f107328050096e79d4c6d9510253ef02f0266ebd1b9774248346e7b7c63
COPY ["app.py", "/app/RF-One Web/app.py"]
COPY ["bank_origin_proxy.py", "/app/RF-One Web/bank_origin_proxy.py"]
DOCKER
cat > "$WD/Dockerfile.stage" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:e85a2827e9ddbc4f106b772b6eecb833f03b3d0ab9bcc005d6f85ec9d64d834f
COPY ["stage_world_bank.py", "/app/RF-One Web/stage_world_bank.py"]
COPY ["bank_origin_proxy.py", "/app/RF-One Web/bank_origin_proxy.py"]
DOCKER

docker build -f "$WD/Dockerfile.prod" -t "$WEB_TARGET" "$WD" >/dev/null
docker build -f "$WD/Dockerfile.stage" -t "$STAGE_TARGET" "$WD" >/dev/null

docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/app/RF-One Web' \
 -v "$WD/test_bank_origin_proxy.py:/tmp/proxy-test.py:ro" \
 "$WEB_TARGET" /tmp/proxy-test.py

docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/app/RF-One Web' \
 -v "$WD/test_bank_origin_proxy.py:/tmp/proxy-test.py:ro" \
 "$STAGE_TARGET" /tmp/proxy-test.py

echo BANK_ORIGIN_PROXY_PROD_AND_STAGE_TESTS_PASS
docker push "$WEB_TARGET" >/dev/null
docker push "$STAGE_TARGET" >/dev/null
echo BANK_ORIGIN_PROXY_PROD_AND_STAGE_IMAGES_PUSHED
