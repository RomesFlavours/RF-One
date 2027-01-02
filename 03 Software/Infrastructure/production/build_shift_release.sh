#!/bin/bash
set -euo pipefail
REGISTRY="418674484214.dkr.ecr.us-east-1.amazonaws.com"
IMAGE="$REGISTRY/rfone-web:${RFONE_SHIFT_IMAGE_TAG:-shift-approved-20270102-r1}"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/${RFONE_SHIFT_SOURCE_SHA:-feature/shift-production-20270101}"
WORK=/tmp/rfone-shift-production-release
mkdir -p "$WORK"
cd "$WORK"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY"
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift.py" -o rf_shift.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift_schedule.py" -o rf_shift_schedule.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift.html" -o rf_shift.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift_home.html" -o rf_shift_home.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/shift_production_wsgi.py" -o shift_production_wsgi.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_production_release.py" -o test_shift_production_release.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_clock_in_seniority.py" -o test_shift_clock_in_seniority.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_location_hours.py" -o test_shift_location_hours.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_gantt_ui.js" -o test_shift_gantt_ui.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_pdf_print.js" -o test_shift_pdf_print.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/patch_shift_home.py" -o patch_shift_home.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/Dockerfile.shift-production" -o Dockerfile
python -m py_compile rf_shift.py rf_shift_schedule.py shift_production_wsgi.py test_shift_production_release.py
node test_shift_gantt_ui.js rf_shift.html
node test_shift_pdf_print.js rf_shift.html
docker build -t "$IMAGE" .
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_clock_in_seniority.py
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_location_hours.py
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_production_release.py
docker push "$IMAGE"
echo SHIFT_PRODUCTION_RELEASE_BUILT_AND_TESTED
