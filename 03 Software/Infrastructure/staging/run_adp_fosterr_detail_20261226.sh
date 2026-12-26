#!/bin/bash
set -euo pipefail
B=rfone-staging-build-418674484214-us-east-1
aws s3 cp s3://$B/source/diagnostic-adp-registry-20261226.sqlite3 /tmp/bank-audit.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/b1072ce85c4e87e1ef907590255f42ba345cf8f8/03%20Software/Infrastructure/staging/audit_adp_fosterr_detail_20261226.py -o /tmp/adp-fosterr.py
python3 /tmp/adp-fosterr.py /tmp/bank-audit.sqlite3
rm -f /tmp/bank-audit.sqlite3
