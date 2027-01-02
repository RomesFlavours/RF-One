#!/bin/bash
set -euo pipefail
REGISTRY=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REGISTRY/rfone-web@sha256:4f1055a3592054d18dd01bffeeac79b00526c8868dfd42fe22643ad77c71c1f6"
IMAGE="$REGISTRY/rfone-web:${RFONE_SHIFT_IMAGE_TAG:-shift-consolidate-20270102-r1}"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/${RFONE_SHIFT_SOURCE_SHA:?Source SHA required}"
WORK=/tmp/rfone-shift-consolidate
mkdir -p "$WORK"
cd "$WORK"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY"
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift.py" -o rf_shift.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift.html" -o rf_shift.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/rfone_data_store/shift_week_storage.py" -o shift_week_storage.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/migrations/env.py" -o env.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/migrations/versions/shw1_20270102_shift_week_storage.py" -o shw1_20270102_shift_week_storage.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_central_storage.py" -o test_shift_central_storage.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_consolidate_ui.js" -o test_shift_consolidate_ui.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_production_release.py" -o test_shift_production_release.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_gantt_ui.js" -o test_shift_gantt_ui.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_pdf_print.js" -o test_shift_pdf_print.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/Dockerfile.shift-consolidate" -o Dockerfile
python -m py_compile rf_shift.py shift_week_storage.py env.py shw1_20270102_shift_week_storage.py test_shift_central_storage.py
node test_shift_gantt_ui.js rf_shift.html
node test_shift_pdf_print.js rf_shift.html
node test_shift_consolidate_ui.js rf_shift.html
mkdir -p /tmp/rfone-crane
curl -fsSL --retry 2 'https://github.com/google/go-containerregistry/releases/download/v0.20.3/go-containerregistry_Linux_x86_64.tar.gz' -o /tmp/rfone-crane.tar.gz
tar -xzf /tmp/rfone-crane.tar.gz -C /tmp/rfone-crane crane
chmod +x /tmp/rfone-crane/crane
test "$(/tmp/rfone-crane/crane digest "$BASE")" = 'sha256:4f1055a3592054d18dd01bffeeac79b00526c8868dfd42fe22643ad77c71c1f6'
FLAT="$REGISTRY/rfone-web:shift-consolidate-flat-local"
/tmp/rfone-crane/crane export "$BASE" - | docker import - "$FLAT"
docker build --build-arg SHIFT_BASE_IMAGE="$FLAT" -t "$IMAGE" .
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_central_storage.py
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_production_release.py
docker push "$IMAGE"
echo SHIFT_CENTRAL_CONSOLIDATION_BUILD_TEST_SUCCEEDED
