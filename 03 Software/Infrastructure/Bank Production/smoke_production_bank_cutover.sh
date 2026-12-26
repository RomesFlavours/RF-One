#!/bin/bash
set -euo pipefail

MAIN='https://rfone.romesflavours.com'
BANK='https://g42u5bw5i8.us-east-1.awsapprunner.com'
check() {
  local expected="$1" path="$2" dest="$3"
  local code
  code=$(curl -sS --connect-timeout 8 --max-time 24 -o /tmp/bank-smoke-result -w '%{http_code}' "$path")
  echo "$dest HTTP $code (expect $expected)"
  [ "$code" = "$expected" ]
}
check 200 "$BANK/health" 'new-bank-health'
check 303 "$BANK/bank/movimenti" 'new-bank-auth-redirect'
check 405 "$BANK/sso/launch" 'new-bank-sso-post-only'
check 303 "$MAIN/bank" 'legacy-bank-redirect'
check 303 "$MAIN/bank/review" 'legacy-review-redirect'
check 302 "$MAIN/bank/launch" 'production-bank-sso-login-required'
check 200 "$MAIN/login" 'other-production-login'
code=$(curl -sS --connect-timeout 8 --max-time 24 -X POST -o /tmp/bank-smoke-result -w '%{http_code}' "$MAIN/bank/review")
echo "legacy-bank-write POST $code (expect 410)"
test "$code" = 410
for path in /registry /compensation; do
  code=$(curl -sS --connect-timeout 8 --max-time 24 -o /tmp/bank-smoke-result -w '%{http_code}' "$MAIN$path")
  echo "other module $path HTTP $code"
  case "$code" in 200|302|303|403|404) ;; *) exit 1;; esac
done
echo RF_BANK_PRODUCTION_CUTOVER_HTTP_SMOKE_PASS
