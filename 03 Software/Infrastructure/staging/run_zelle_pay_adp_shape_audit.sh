#!/bin/bash
set -eu
aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/zelle-pay-adp-audit-20261226.sqlite3 /tmp/zelle-pay-adp-audit.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/9659e5236fa3d49e59321e0a2794fd39a5480d57/03%20Software/Infrastructure/staging/zelle_pay_adp_shape_audit.py -o /tmp/audit-zelle-adp.py
python3 /tmp/audit-zelle-adp.py /tmp/zelle-pay-adp-audit.sqlite3
rm -f /tmp/zelle-pay-adp-audit.sqlite3
