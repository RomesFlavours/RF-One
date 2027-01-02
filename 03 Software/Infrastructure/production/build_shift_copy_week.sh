#!/bin/bash
set -euo pipefail
REGISTRY="418674484214.dkr.ecr.us-east-1.amazonaws.com"
IMAGE="$REGISTRY/rfone-web:${RFONE_SHIFT_IMAGE_TAG:-shift-copy-week-20270102-r1}"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/${RFONE_SHIFT_SOURCE_SHA:-feature/shift-production-20270101}"
WORK=/tmp/rfone-shift-production-release
mkdir -p "$WORK"
cd "$WORK"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY"
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift.py" -o rf_shift.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift_schedule.py" -o rf_shift_schedule.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift.html" -o rf_shift.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift_home.html" -o rf_shift_home.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift_copy.html" -o rf_shift_copy.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_copy_week.js" -o test_shift_copy_week.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/shift_production_wsgi.py" -o shift_production_wsgi.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_production_release.py" -o test_shift_production_release.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_clock_in_seniority.py" -o test_shift_clock_in_seniority.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_location_hours.py" -o test_shift_location_hours.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_gantt_ui.js" -o test_shift_gantt_ui.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_pdf_print.js" -o test_shift_pdf_print.js
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/patch_shift_home.py" -o patch_shift_home.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/Dockerfile.shift-copy-week" -o Dockerfile
python -m py_compile rf_shift.py rf_shift_schedule.py shift_production_wsgi.py test_shift_production_release.py
node test_shift_gantt_ui.js rf_shift.html
node test_shift_pdf_print.js rf_shift.html
node test_shift_copy_week.js rf_shift_copy.html
# The current live image cannot be expanded by Docker's overlay2 (>max
# layer depth). crane exports the SAME immutable ECR image's merged filesystem
# without Docker unpacking its layer chain. Docker imports one flattened layer.
BASE="$REGISTRY/rfone-web@sha256:4f1055a3592054d18dd01bffeeac79b00526c8868dfd42fe22643ad77c71c1f6"
FLAT="$REGISTRY/rfone-web:shift-build-flat-local"
curl -fsSL --retry 2 'https://github.com/google/go-containerregistry/releases/download/v0.20.3/go-containerregistry_Linux_x86_64.tar.gz' -o /tmp/rfone-crane.tar.gz
mkdir -p /tmp/rfone-crane
tar -xzf /tmp/rfone-crane.tar.gz -C /tmp/rfone-crane crane
chmod +x /tmp/rfone-crane/crane
test "$(/tmp/rfone-crane/crane digest "$BASE")" = 'sha256:4f1055a3592054d18dd01bffeeac79b00526c8868dfd42fe22643ad77c71c1f6'
/tmp/rfone-crane/crane export "$BASE" - | docker import - "$FLAT"
docker build --build-arg SHIFT_BASE_IMAGE="$FLAT" -t "$IMAGE" .
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_clock_in_seniority.py
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_location_hours.py
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_production_release.py
docker push "$IMAGE"
echo SHIFT_COPY_WEEK_RELEASE_BUILD_TEST_PASS
