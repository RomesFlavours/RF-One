#!/bin/bash
set -eu
aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-alyssa-1424-audit-20261226.sqlite3 /tmp/bank_alyssa.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/1548ac9a13d7eacbf424d6d79a77a9df77af1ca7/03%20Software/Infrastructure/staging/audit_zelle_alyssa_1424.py -o /tmp/audit_alyssa.py
python3 /tmp/audit_alyssa.py
rm -f /tmp/bank_alyssa.sqlite3
