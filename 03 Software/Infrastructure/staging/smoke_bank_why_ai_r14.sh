#!/bin/bash
set -euo pipefail

SITE='https://q5pnyrdr6h.us-east-1.awsapprunner.com'
code=$(curl -sS --connect-timeout 8 --max-time 25 -o /tmp/bank-why-ai-health -w '%{http_code}' "$SITE/health")
echo "BANK_WHY_AI_R14_HEALTH_HTTP $code"
test "$code" = 200

code=$(curl -sS --connect-timeout 8 --max-time 25 -o /tmp/bank-why-ai-js -w '%{http_code}' "$SITE/static/js/bank-movements.js?build=bank-why-ai-r14")
echo "BANK_WHY_AI_R14_JS_HTTP $code"
test "$code" = 200
node --check /tmp/bank-why-ai-js
grep -q 'function naturalPhrase(value,count)' /tmp/bank-why-ai-js
grep -q "timer=setTimeout(askAI,850)" /tmp/bank-why-ai-js
grep -q "'/bank/movimenti/why-ai-suggest'" /tmp/bank-why-ai-js
grep -q "whyAskAI" /tmp/bank-why-ai-js
grep -q 'consolidationDialog' /tmp/bank-why-ai-js
grep -q 'newWhoDialog' /tmp/bank-why-ai-js
grep -q 'detail-header' /tmp/bank-why-ai-js
echo 'BANK_WHY_AI_R14_PUBLISHED_CLIENT_PASS'

code=$(curl -sS --connect-timeout 8 --max-time 25 -o /dev/null -w '%{http_code}' "$SITE/bank/movimenti")
echo "BANK_WHY_AI_R14_AUTH_HTTP $code"
test "$code" = 302

code=$(curl -sS --connect-timeout 8 --max-time 25 -o /tmp/bank-why-ai-anon-post -w '%{http_code}' -X POST --data-urlencode 'query=trasloco privato' "$SITE/bank/movimenti/why-ai-suggest")
echo "BANK_WHY_AI_R14_ANONYMOUS_POST_HTTP $code"
test "$code" = 302 -o "$code" = 401 -o "$code" = 403
echo 'BANK_WHY_AI_R14_SMOKE_PASS'
