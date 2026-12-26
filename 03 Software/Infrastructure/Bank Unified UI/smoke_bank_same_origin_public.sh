#!/bin/bash
set -euo pipefail

PROD='https://rfone.romesflavours.com'
STAGE='https://ztfr9wqfvq.us-east-1.awsapprunner.com'
BANK_PROD='https://g42u5bw5i8.us-east-1.awsapprunner.com'
BANK_STAGE='https://q5pnyrdr6h.us-east-1.awsapprunner.com'

http_code() {
  local address="$1"
  curl -sS --max-time 25 --connect-timeout 7 -o /tmp/bank-url-body \
       -w '%{http_code}' "$address"
}
for direct in "$BANK_PROD" "$BANK_STAGE"; do
  code=$(http_code "$direct/health")
  echo "BANK_BACKEND_HEALTH host=$direct status=$code"
  test "$code" = 200
  code=$(http_code "$direct/bank/movimenti")
  echo "BANK_BACKEND_ANON status=$code"
  test "$code" = 303 -o "$code" = 302
done
for main in "$PROD" "$STAGE"; do
  code=$(http_code "$main/health")
  echo "RFONE_PARENT_HEALTH host=$main status=$code"
  test "$code" = 200
  for path in /bank /bank/movimenti /bank/instructions /bank/_assets/static/css/rf-one.css; do
    code=$(http_code "$main$path")
    echo "RFONE_SAME_ORIGIN host=$main path=$path anonymous_status=$code"
    test "$code" = 302 -o "$code" = 303 -o "$code" = 403
    # Never leave an unauthorized Bank GET reachable.
  done
  code=$(http_code "$main/login")
  echo "RFONE_PARENT_LOGIN status=$code"
  test "$code" = 200
done
code=$(http_code "$PROD/compensation")
echo "RFONE_COMPENSATION_UNAFFECTED status=$code"
test "$code" = 200 -o "$code" = 302 -o "$code" = 303

echo RFONE_BANK_PUBLIC_URL_SMOKE_PASS
