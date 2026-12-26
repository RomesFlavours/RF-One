#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
STAGE_BASE="$REG/rfone-staging-foundation-web@sha256:a3bff70f00cbc39f184a668b2429a038ff58f1eca4b0097fab6b4d18f2251866"
PROD_BASE="$REG/rfone-bank@sha256:028bb9fdcfe013b8a65a682d76ca6a5245bed56d36d88eaf83bb7f31d0f8e8c8"
STAGE_TARGET="$REG/rfone-staging-foundation-web:bank-unified-rfone-shell-20261226-r15"
PROD_TARGET="$REG/rfone-bank:bank-r14-rfone-shell-20261226-r2"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/fix/bank-r14-unified-shell-proxy-20261226/03%20Software/Infrastructure/Bank%20Unified%20UI'
WD=/tmp/bank-unified-shell-r15
mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$STAGE_BASE" >/dev/null
docker pull "$PROD_BASE" >/dev/null

curl -fsSL "$ROOT/patch_bank_shell.py" -o "$WD/patch_bank_shell.py"
curl -fsSL "$ROOT/bank_instructions.html" -o "$WD/bank_instructions.html"

docker create --name rfone-bank-r14-shell-source "$STAGE_BASE" >/dev/null
docker cp "rfone-bank-r14-shell-source:/srv/bank/app/RF-One Web/templates/base.html" "$WD/base_before.html"
docker cp "rfone-bank-r14-shell-source:/srv/bank/app/RF-One Web/templates/_bank_macros.html" "$WD/macro_before.html"
docker cp "rfone-bank-r14-shell-source:/srv/bank/app/RF-One Web/templates/bank_movements.html" "$WD/movimenti_before.html"
docker cp "rfone-bank-r14-shell-source:/srv/bank/app/RF-One Web/static/js/bank-movements.js" "$WD/bank-movements_before.js"
docker cp "rfone-bank-r14-shell-source:/srv/bank/staging_bank_server.py" "$WD/staging_bank_server_before.py"
docker rm rfone-bank-r14-shell-source >/dev/null

docker create --name rfone-bank-prod-shell-source "$PROD_BASE" >/dev/null
docker cp "rfone-bank-prod-shell-source:/srv/bank/production_bank_server.py" "$WD/production_bank_server_before.py"
docker rm rfone-bank-prod-shell-source >/dev/null

python3 "$WD/patch_bank_shell.py" \
 "$WD/base_before.html" "$WD/base.html" \
 "$WD/macro_before.html" "$WD/_bank_macros.html" \
 "$WD/movimenti_before.html" "$WD/bank_movements.html" \
 "$WD/bank-movements_before.js" "$WD/bank-movements.js" \
 "$WD/production_bank_server_before.py" "$WD/production_bank_server.py" \
 "$WD/staging_bank_server_before.py" "$WD/staging_bank_server.py" \
 "$WD/bank_instructions.html"

node --check "$WD/bank-movements.js"
python3 -m py_compile "$WD/production_bank_server.py" "$WD/staging_bank_server.py"

python3 - <<'PY'
from pathlib import Path
p=Path('/tmp/bank-unified-shell-r15')
base=(p/'base.html').read_text()
macro=(p/'_bank_macros.html').read_text()
movement=(p/'bank_movements.html').read_text()
js=(p/'bank-movements.js').read_text()
how=(p/'bank_instructions.html').read_text()
assert "BANK_PARENT_HOME_URL" in base and "BANK_PARENT_HOME_URL" in macro
assert "How works" in macro and "bank_instructions" in macro
assert "compact(false);" in movement
assert "rfbank.movimenti.compactHeader.v3" in movement
assert ".movements-wrap .brand-logo { height:76px;" in movement
assert "How works" in how and "Consolida Bank" in how
assert "bank.module_nav('instructions')" in how
assert "consolidationDialog" in js and "newWhoDialog" in js
assert "bank/movimenti" in how
assert 'BANK_PARENT_HOME_URL' in (p/'production_bank_server.py').read_text()
assert 'BANK_PARENT_HOME_URL' in (p/'staging_bank_server.py').read_text()
print('BANK_PROD_AND_STAGE_SAME_RFONE_SHELL_PASS')
PY

cat > "$WD/Dockerfile.stage" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:a3bff70f00cbc39f184a668b2429a038ff58f1eca4b0097fab6b4d18f2251866
COPY ["base.html", "/srv/bank/app/RF-One Web/templates/base.html"]
COPY ["_bank_macros.html", "/srv/bank/app/RF-One Web/templates/_bank_macros.html"]
COPY ["bank_movements.html", "/srv/bank/app/RF-One Web/templates/bank_movements.html"]
COPY ["bank-movements.js", "/srv/bank/app/RF-One Web/static/js/bank-movements.js"]
COPY ["bank_instructions.html", "/srv/bank/app/RF-One Web/templates/bank_instructions.html"]
COPY ["staging_bank_server.py", "/srv/bank/staging_bank_server.py"]
DOCKER

cat > "$WD/Dockerfile.prod" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-bank@sha256:028bb9fdcfe013b8a65a682d76ca6a5245bed56d36d88eaf83bb7f31d0f8e8c8
COPY ["base.html", "/srv/bank/app/RF-One Web/templates/base.html"]
COPY ["_bank_macros.html", "/srv/bank/app/RF-One Web/templates/_bank_macros.html"]
COPY ["bank_movements.html", "/srv/bank/app/RF-One Web/templates/bank_movements.html"]
COPY ["bank-movements.js", "/srv/bank/app/RF-One Web/static/js/bank-movements.js"]
COPY ["bank_instructions.html", "/srv/bank/app/RF-One Web/templates/bank_instructions.html"]
COPY ["production_bank_server.py", "/srv/bank/production_bank_server.py"]
DOCKER

docker build -f "$WD/Dockerfile.stage" -t "$STAGE_TARGET" "$WD" >/dev/null
docker build -f "$WD/Dockerfile.prod" -t "$PROD_TARGET" "$WD" >/dev/null
echo BANK_SHELL_BOTH_IMAGES_BUILT
docker push "$STAGE_TARGET" >/dev/null
docker push "$PROD_TARGET" >/dev/null
echo BANK_SHELL_BOTH_IMAGES_PUSHED
