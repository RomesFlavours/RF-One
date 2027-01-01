#!/bin/bash
set -euo pipefail
REG=418674484214.dkr.ecr.us-east-1.amazonaws.com
IMAGE="$REG/rfone-staging-foundation-web:${RFONE_DOSSIER_IMAGE_TAG:-legal-entity-dossier-20270101-r3}"
ROOT="https://raw.githubusercontent.com/RomesFlavours/RF-One/${RFONE_DOSSIER_SOURCE_SHA:-feature/legal-entity-workweek-20270101}"
D=/tmp/rfone-legal-dossier-release
mkdir -p "$D"
cd "$D"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin "$REG"
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/app.py" -o app.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/legal_workweek_uat_preview.py" -o legal_workweek_uat_preview.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/workweek_settings_routes.py" -o workweek_settings_routes.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/templates/admin_legal_entity_form.html" -o admin_legal_entity_form.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/templates/_legal_compliance_fields.html" -o _legal_compliance_fields.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/templates/admin_legal_entities.html" -o admin_legal_entities.html
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/rfone_data_store/legal_entity_registry.py" -o legal_entity_registry.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/migrations/env.py" -o env.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Data%20Store/migrations/versions/leg1_20270101_legal_entity_dossier.py" -o leg1_20270101_legal_entity_dossier.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/tests/test_legal_entity_dossier_http.py" -o test_legal_entity_dossier_http.py
curl -fsSL "$ROOT/03%20Software/RF-One%20Web/Dockerfile.legal-entity-dossier" -o Dockerfile
python -m py_compile app.py legal_workweek_uat_preview.py legal_entity_registry.py test_legal_entity_dossier_http.py
docker build -t "$IMAGE" .
docker run --rm --entrypoint python "$IMAGE" tests/test_legal_entity_dossier_http.py
docker run --rm --entrypoint python "$IMAGE" tests/test_legal_workweek_uat_preview.py
docker run --rm --entrypoint python "$IMAGE" tests/test_legal_entity_workweek_placement.py
docker push "$IMAGE"
