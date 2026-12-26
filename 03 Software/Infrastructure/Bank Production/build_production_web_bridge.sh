#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-web@sha256:41c35e92caed17d53b69e0be0f184317e1603df43b7570b4a2dba78ac8ee934d"
TARGET="$REG/rfone-web:bank-r14-production-bridge-20261226"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/eb75423595b77d572479a7a36f7d0541bbcfbdd4/03%20Software/Infrastructure/Bank%20Production'
WD=/tmp/rfone-web-bank-bridge
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null

curl -fsSL "$ROOT/patch_production_web_bank_bridge.py" -o "$WD/patch.py"
curl -fsSL "$ROOT/production_bank_sso.py" -o "$WD/production_bank_sso.py"

docker create --name rfone-web-before-bank-cutover "$BASE" >/dev/null
docker cp 'rfone-web-before-bank-cutover:/app/RF-One Web/app.py' "$WD/app_before.py"
docker rm rfone-web-before-bank-cutover >/dev/null

python3 "$WD/patch.py" "$WD/app_before.py" "$WD/app.py"
python3 -m py_compile "$WD/app.py" "$WD/production_bank_sso.py"
python3 - <<'PY'
from pathlib import Path
d=Path('/tmp/rfone-web-bank-bridge')
old=(d/'app_before.py').read_text()
new=(d/'app.py').read_text()
assert 'RF-BANK-PRODUCTION-CUTOVER-20261226' in new
assert old.count('register_bank_routes(')==new.count('register_bank_routes(')
assert old.count('register_compensation_routes(')==new.count('register_compensation_routes(')
assert old.count('register_tips_validation_routes(')==new.count('register_tips_validation_routes(')
assert old.count('register_organizational_responsibility_routes(')==new.count('register_organizational_responsibility_routes(')
assert "path == '/bank/launch'" not in new  # direct source uses double quotes
assert 'path == "/bank/launch"' in new
assert 'bank_production_launch' in new
assert 'name=' not in new[new.index("def bank_production_launch"):new.index("register_bank_routes(")]
print('RFONE_PRODUCTION_OTHER_MODULES_UNMODIFIED_PASS')
PY

cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-web@sha256:41c35e92caed17d53b69e0be0f184317e1603df43b7570b4a2dba78ac8ee934d
COPY ["app.py", "/app/RF-One Web/app.py"]
COPY ["production_bank_sso.py", "/app/RF-One Web/production_bank_sso.py"]
DOCKER

docker build -t "$TARGET" "$WD"
docker push "$TARGET"
echo "RFONE_PRODUCTION_BANK_BRIDGE_IMAGE_READY"
