#!/bin/bash
set -euo pipefail
REGISTRY="418674484214.dkr.ecr.us-east-1.amazonaws.com"
IMAGE="$REGISTRY/rfone-web:${RFONE_DOSSIER_IMAGE_TAG:-legal-entity-dossier-20270101-r1}"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/${RFONE_DOSSIER_RELEASE_SOURCE_SHA:-feature/legal-entity-dossier-production-20270101}"
DIR=/tmp/rfone-dossier-production-release
mkdir -p "$DIR"
cd "$DIR"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REGISTRY"
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/legal_entity_admin_routes.py" -o legal_entity_admin_routes.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/legal_entity_dossier_wsgi.py" -o legal_entity_dossier_wsgi.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/workweek_settings_routes.py" -o workweek_settings_routes.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/templates/admin_legal_entity_form.html" -o admin_legal_entity_form.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/templates/_legal_compliance_fields.html" -o _legal_compliance_fields.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/rfone_data_store/legal_entity_registry.py" -o legal_entity_registry.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/migrations/env.py" -o env.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/migrations/versions/leg1_20270101_legal_entity_dossier.py" -o leg1_20270101_legal_entity_dossier.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_legal_entity_dossier_production.py" -o test_legal_entity_dossier_production.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/patch_legal_home.py" -o patch_legal_home.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/Dockerfile.legal-entity-production" -o Dockerfile
python -m py_compile legal_entity_admin_routes.py legal_entity_dossier_wsgi.py legal_entity_registry.py test_legal_entity_dossier_production.py
docker build -f Dockerfile -t "$IMAGE" .
docker run --rm --entrypoint python "$IMAGE" tests/test_legal_entity_dossier_production.py
docker push "$IMAGE"
