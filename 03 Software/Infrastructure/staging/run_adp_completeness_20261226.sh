#!/bin/bash
set -euo pipefail
B=rfone-staging-build-418674484214-us-east-1
aws s3 cp s3://$B/source/diagnostic-adp-registry-20261226.sqlite3 /tmp/bank-audit.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/bf232bcee8b3d3d1cc57084766fbb8cd54009d5f/03%20Software/Infrastructure/staging/audit_adp_completeness_20261226.py -o /tmp/coverage.py
python3 /tmp/coverage.py /tmp/bank-audit.sqlite3
rm -f /tmp/bank-audit.sqlite3
