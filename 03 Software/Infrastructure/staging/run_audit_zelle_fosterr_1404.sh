#!/bin/bash
set -euo pipefail
B=rfone-staging-build-418674484214-us-east-1
aws s3 cp s3://$B/source/bank-fosterr-1404-readonly-20261226.sqlite3 /tmp/fosterr.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/6ab7b2782c23276e0026ebdab24abeeb8f13100b/03%20Software/Infrastructure/staging/audit_zelle_fosterr_1404.py -o /tmp/audit_fosterr.py
python3 /tmp/audit_fosterr.py /tmp/fosterr.sqlite3
rm -f /tmp/fosterr.sqlite3
