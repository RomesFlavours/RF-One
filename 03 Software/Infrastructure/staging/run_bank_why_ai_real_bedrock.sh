#!/bin/bash
set -euo pipefail
ROOT='https://raw.githubusercontent.com/RomesFlavours/RF-One/5ee3e705bf242493df17383bbffa2dbf51e4c921/03%20Software'
WD=/tmp/bank-why-ai-live-model
mkdir -p "$WD"
curl -fsSL "$ROOT/RF-One%20Web/bank_why_ai.py" -o "$WD/bank_why_ai.py"
curl -fsSL "$ROOT/Infrastructure/staging/test_bank_why_ai_real_bedrock.py" -o "$WD/test.py"
aws s3 cp s3://rfone-staging-build-418674484214-us-east-1/source/bank-why-ai-catalog-audit-20261226.sqlite3 "$WD/catalog.sqlite3" >/dev/null
python3 -c "import boto3,botocore" || python3 -m pip install -q boto3
PYTHONPATH="$WD" AWS_REGION=us-east-1 python3 "$WD/test.py" "$WD/catalog.sqlite3"
rm -f "$WD/catalog.sqlite3"
echo BANK_WHY_AI_LIVE_BEDROCK_CHECK_DONE
