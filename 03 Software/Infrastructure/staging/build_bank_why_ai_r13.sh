#!/bin/bash
set -euo pipefail

REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REG/rfone-staging-foundation-web@sha256:b044d36a04397fa1c36a27b8666d2a63687137ee9e6ecc5497828bf0e1ad21bb"
TARGET="$REG/rfone-staging-foundation-web:bank-why-ai-search-20261226-r13"
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/c5a84a0c2a4ab13eea10a60b81c9d86c57fd82f1/03%20Software'
WD=/tmp/bank-why-ai-r13

mkdir -p "$WD"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG" >/dev/null
docker pull "$BASE" >/dev/null
curl -fsSL "$ROOT/Infrastructure/staging/patch_bank_why_ai_picker.py" -o "$WD/patch.py"
curl -fsSL "$ROOT/RF-One%20Web/bank_why_ai.py" -o "$WD/bank_why_ai.py"
curl -fsSL "$ROOT/RF-One%20Web/test_bank_why_ai.py" -o "$WD/test_bank_why_ai.py"

docker create --name bank-why-r12-source "$BASE" >/dev/null
docker cp 'bank-why-r12-source:/srv/bank/app/RF-One Web/bank_movements.py' "$WD/bank_movements_before.py"
docker cp 'bank-why-r12-source:/srv/bank/app/RF-One Web/templates/bank_movements.html' "$WD/bank_movements_before.html"
docker cp 'bank-why-r12-source:/srv/bank/app/RF-One Web/static/js/bank-movements.js' "$WD/bank-movements-before.js"
docker rm bank-why-r12-source >/dev/null

python3 "$WD/patch.py" \
 "$WD/bank_movements_before.py" "$WD/bank_movements.py" \
 "$WD/bank_movements_before.html" "$WD/bank_movements.html" \
 "$WD/bank-movements-before.js" "$WD/bank-movements.js"
python3 -m py_compile "$WD/bank_movements.py" "$WD/bank_why_ai.py" "$WD/patch.py"
node --check "$WD/bank-movements.js"
python3 - <<'PY'
from pathlib import Path
d=Path('/tmp/bank-why-ai-r13')
h=(d/'bank_movements.html').read_text()
p=(d/'bank_movements.py').read_text()
js=(d/'bank-movements.js').read_text()
assert h.count('id="whyAskAI"')==1
assert h.count('id="whyAIStatus"')==1
assert 'wp-ai-reason' in h and 'Parola o domanda' in h
assert "URL+'/why-ai-suggest'" in p
assert "auth.require_csrf()" in p
assert "bank_why_ai.suggest_why(question, cats['why'])" in p
assert js.count('function pickWhy(row){')==1
assert "function naturalPhrase(value,count)" in js
assert "timer=setTimeout(askAI,850)" in js
assert "'/bank/movimenti/why-ai-suggest'" in js
assert "const valid=Array.isArray(response.suggestions)" in js
assert "selected=Number(b.dataset.reason)" in js
assert "commitCell(row,'why',selected,!!initial)" in js
assert "consolidationDialog" in js and "newWhoDialog" in js and "detail-header" in js
print('BANK_WHY_AI_STATIC_REGRESSION_PASS')
PY

cat > "$WD/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web@sha256:b044d36a04397fa1c36a27b8666d2a63687137ee9e6ecc5497828bf0e1ad21bb
COPY ["bank_movements.py", "/srv/bank/app/RF-One Web/bank_movements.py"]
COPY ["bank_movements.html", "/srv/bank/app/RF-One Web/templates/bank_movements.html"]
COPY ["bank-movements.js", "/srv/bank/app/RF-One Web/static/js/bank-movements.js"]
COPY ["bank_why_ai.py", "/srv/bank/app/RF-One Web/bank_why_ai.py"]
DOCKER

docker build -t "$TARGET" "$WD"
docker run --rm --entrypoint python \
 -e 'PYTHONPATH=/srv/bank/app/RF-One Web:/srv/bank/app/RF-One Data Store' \
 -v "$WD/test_bank_why_ai.py:/tmp/test_bank_why_ai.py:ro" \
 "$TARGET" /tmp/test_bank_why_ai.py

echo 'BANK_WHY_AI_R13_ALL_TESTS_PASS'
docker push "$TARGET"
echo 'BANK_WHY_AI_R13_PUSH_OK'
