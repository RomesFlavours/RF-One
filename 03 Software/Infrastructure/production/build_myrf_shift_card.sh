#!/bin/bash
set -euo pipefail
REGISTRY="418674484214.dkr.ecr.us-east-1.amazonaws.com"
BASE="$REGISTRY/rfone-web@sha256:3a82164d0b4f452f9c26c4fa319f1521326d77f32f9d0a2201d52235ef56ebc3"
IMAGE="$REGISTRY/rfone-web:${RFONE_MYRF_SHIFT_IMAGE_TAG:-myrf-shift-card-20270102-r1}"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/${RFONE_MYRF_SHIFT_SHA:?Commit SHA required}"
WORK=/tmp/rfone-myrf-shift
mkdir -p "$WORK";cd "$WORK"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY"
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/app.py" -o app.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/templates/home.html" -o home.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_shift_production_release.py" -o test_shift_production_release.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/Dockerfile.myrf-shift-card" -o Dockerfile
python -m py_compile app.py test_shift_production_release.py
mkdir -p /tmp/rfone-crane
curl -fsSL --retry 2 'https://github.com/google/go-containerregistry/releases/download/v0.20.3/go-containerregistry_Linux_x86_64.tar.gz' -o /tmp/rfone-crane.tar.gz
tar -xzf /tmp/rfone-crane.tar.gz -C /tmp/rfone-crane crane
chmod +x /tmp/rfone-crane/crane
test "$(/tmp/rfone-crane/crane digest "$BASE")" = 'sha256:3a82164d0b4f452f9c26c4fa319f1521326d77f32f9d0a2201d52235ef56ebc3'
/tmp/rfone-crane/crane export "$BASE" - | docker import - "$REGISTRY/rfone-web:myrf-shift-flat-local"
docker build --build-arg RFONE_BASE="$REGISTRY/rfone-web:myrf-shift-flat-local" -t "$IMAGE" .
docker run --rm -e 'PYTHONPATH=/app/RF-One Data Store:/app/RF-One Web' --entrypoint python "$IMAGE" tests/test_shift_production_release.py
docker push "$IMAGE"
echo MYRF_SHIFT_CARD_PRODUCTION_BUILD_TEST_SUCCEEDED
