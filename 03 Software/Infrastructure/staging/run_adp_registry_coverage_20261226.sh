#!/bin/bash
set -euo pipefail
B=rfone-staging-build-418674484214-us-east-1
aws s3 cp s3://$B/source/diagnostic-adp-registry-20261226.sqlite3 /tmp/bank-audit.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/c38b557fbce90aa539699234b221d5fc76f60287/03%20Software/Infrastructure/staging/audit_adp_registry_coverage_20261226.py -o /tmp/audit-adp-registry.py
python3 /tmp/audit-adp-registry.py /tmp/bank-audit.sqlite3
rm -f /tmp/bank-audit.sqlite3
