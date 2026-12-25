#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:58f300a93f5d204ac6b9cec6bb16690a53a138dc0d4ea6b6cc2b2b4d124abf99"
TARGET="$REG/rfone-staging-foundation-web:bank-movimenti-drawer-fix-20261225-r9"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/38c1562b50a790a5cdffe37304b91251d2371805/03%20Software'
WD=/tmp/bank-drawer-fix-r9

mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/Infrastructure/staging/patch_bank_movimenti_drawer.py" -o "$WD/patch.py"

docker create --name bank-r8-drawer-source "$BASE" >/dev/null
docker cp "bank-r8-drawer-source:/srv/bank/app/RF-One Web/templates/bank_movements.html" "$WD/bank_movements_before.html"
docker cp "bank-r8-drawer-source:/srv/bank/app/RF-One Web/static/js/bank-movements.js" "$WD/bank-movements-before.js"
docker rm bank-r8-drawer-source >/dev/null

python3 "$WD/patch.py" "$WD/bank_movements_before.html" "$WD/bank_movements.html" \
 "$WD/bank-movements-before.js" "$WD/bank-movements.js"

node --check "$WD/bank-movements.js"
python3 - <<'PY'
from pathlib import Path
html=Path('/tmp/bank-drawer-fix-r9/bank_movements.html').read_text()
js=Path('/tmp/bank-drawer-fix-r9/bank-movements.js').read_text()
assert '#viewport{min-width:0;max-width:100%;overflow-x:auto;overflow-y:auto' in html
assert '#area:has(#drawer:not([hidden])){display:grid;grid-template-columns:minmax(0,1fr) minmax(280px,340px)' in html
assert '#drawer{width:100%;min-width:0;max-width:100%;box-sizing:border-box;' in html
assert '#drawer .detail-header{position:sticky;top:-14px;z-index:2;' in html
assert '@media(max-width:1100px){#area:has(#drawer:not([hidden])){display:block}' in html
assert 'line detail-header' in js
assert "$('drawer').scrollTop=0" in js
assert 'consolidationDialog' in js and "'Consolidati'" in js
assert 'Riconcilia questo movimento' not in html
print('BANK_DRAWER_LAYOUT_REGRESSION_PASS')
PY

cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:58f300a93f5d204ac6b9cec6bb16690a53a138dc0d4ea6b6cc2b2b4d124abf99
COPY ["bank_movements.html", "/srv/bank/app/RF-One Web/templates/bank_movements.html"]
COPY ["bank-movements.js", "/srv/bank/app/RF-One Web/static/js/bank-movements.js"]
DOCKER
docker build -t "$TARGET" "$WD"
echo 'BANK_DRAWER_R9_BUILD_PASS'
docker push "$TARGET"
echo 'BANK_DRAWER_R9_PUSH_PASS'
