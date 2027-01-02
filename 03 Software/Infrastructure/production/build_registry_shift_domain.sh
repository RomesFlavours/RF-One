#!/bin/bash
set -euo pipefail
REGISTRY=418674484214.dkr.ecr.us-east-1.amazonaws.com
BASE="$REGISTRY/rfone-web@sha256:969bbaeb510dddd08e2509ef49655c27b536c4038c5cfa07cec54ba0c6bc9e50"
IMAGE="$REGISTRY/rfone-web:${RFONE_REGISTRY_SHIFT_TAG:-registry-shift-domain-20270102-r1}"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/${RFONE_REGISTRY_SHIFT_SHA:?Git commit SHA required}"
WORK=/tmp/rfone-registry-shift
mkdir -p "$WORK";cd "$WORK"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY"
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/app.py" -o app.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/domain_registry.py" -o domain_registry.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/rf_shift.py" -o rf_shift.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/templates/home.html" -o home.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_production_release.py" -o test_shift_production_release.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_registry_authorization.py" -o test_shift_registry_authorization.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/Dockerfile.registry-shift-domain" -o Dockerfile
python -m py_compile app.py domain_registry.py rf_shift.py test_shift_registry_authorization.py
mkdir -p /tmp/rfone-crane
curl -fsSL --retry 2 'https://github.com/google/go-containerregistry/releases/download/v0.20.3/go-containerregistry_Linux_x86_64.tar.gz' -o /tmp/rfone-crane.tar.gz
tar -xzf /tmp/rfone-crane.tar.gz -C /tmp/rfone-crane crane
chmod +x /tmp/rfone-crane/crane
test "$(/tmp/rfone-crane/crane digest "$BASE")" = 'sha256:969bbaeb510dddd08e2509ef49655c27b536c4038c5cfa07cec54ba0c6bc9e50'
/tmp/rfone-crane/crane export "$BASE" - | docker import - "$REGISTRY/rfone-web:registry-shift-flat-local"
docker build --build-arg RFONE_BASE="$REGISTRY/rfone-web:registry-shift-flat-local" -t "$IMAGE" .
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_registry_authorization.py
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_production_release.py
docker push "$IMAGE"
echo REGISTRY_SHIFT_DOMAIN_RELEASE_TESTS_PASS
