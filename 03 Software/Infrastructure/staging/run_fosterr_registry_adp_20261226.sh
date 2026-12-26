#!/bin/bash
set -euo pipefail
B=rfone-staging-build-418674484214-us-east-1
aws s3 cp s3://$B/source/diagnostic-adp-registry-20261226.sqlite3 /tmp/registry-adp.sqlite3 >/dev/null
curl -fsSL https://raw.githubusercontent.com/RomesFlavours/RF-One/9c518a43cfb0eebd52c5246f1e9ceb31f7c8316a/03%20Software/Infrastructure/staging/audit_fosterr_registry_adp_20261226.py -o /tmp/audit-registry-adp.py
python3 /tmp/audit-registry-adp.py /tmp/registry-adp.sqlite3
rm -f /tmp/registry-adp.sqlite3
