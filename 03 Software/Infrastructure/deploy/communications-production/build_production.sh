#!/bin/sh
# Builds an ADDITIVE release from the exact current production base image.
# This script must be run in rfone-web-build with its existing release role.
set -eu
REPO=/tmp/communications-production-source
OUT=/tmp/communications-prod-overlay
ECR=418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-web
BASE="$ECR:company-0c396be-web-r2"
IMAGE="$ECR:communications-20270101-r1"
mkdir -p "$OUT/templates"
for name in communications_routes.py communications_production_adapters.py review_guidelines.py review_insights.py review_intake.py; do
    cp "$REPO/03 Software/RF-One Web/$name" "$OUT/"
done
cp "$REPO/03 Software/RF-One Web/templates/communications_desk.html" "$OUT/templates/"
cp "$REPO/03 Software/RF-One Web/templates/review_instructions.html" "$OUT/templates/"
cp "$REPO/03 Software/Infrastructure/deploy/communications-production/overlay_prod.py" "$OUT/"
cp "$REPO/03 Software/Infrastructure/deploy/communications-production/production_smoke.py" "$OUT/"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin 418674484214.dkr.ecr.us-east-1.amazonaws.com
docker pull "$BASE"
BASE_USER=$(docker image inspect --format '{{.Config.User}}' "$BASE")
cat > "$OUT/Dockerfile" <<'DOCKER'
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-web:company-0c396be-web-r2
USER root
RUN pip install --no-cache-dir "Pillow>=11.0,<13.0"
COPY ["communications_routes.py", "/app/RF-One Web/communications_routes.py"]
COPY ["communications_production_adapters.py", "/app/RF-One Web/communications_production_adapters.py"]
COPY ["review_guidelines.py", "/app/RF-One Web/review_guidelines.py"]
COPY ["review_insights.py", "/app/RF-One Web/review_insights.py"]
COPY ["review_intake.py", "/app/RF-One Web/review_intake.py"]
COPY ["templates/communications_desk.html", "/app/RF-One Web/templates/communications_desk.html"]
COPY ["templates/review_instructions.html", "/app/RF-One Web/templates/review_instructions.html"]
COPY ["overlay_prod.py", "/tmp/communications_overlay_prod.py"]
COPY ["production_smoke.py", "/tmp/communications_production_smoke.py"]
RUN python /tmp/communications_overlay_prod.py && python -m py_compile "/app/RF-One Web/app.py" "/app/RF-One Web/communications_routes.py" "/app/RF-One Web/communications_production_adapters.py" "/app/RF-One Web/review_guidelines.py" "/app/RF-One Web/review_insights.py" "/app/RF-One Web/review_intake.py"
DOCKER
if [ -n "$BASE_USER" ]; then printf 'USER %s\n' "$BASE_USER" >> "$OUT/Dockerfile"; fi
cd "$OUT"
docker build --pull=false -t "$IMAGE" .
docker run --rm --entrypoint python -e RFONE_WEB_TEST_SECRET_KEY=production-route-uat-only-not-a-real-secret-123456 -e RFONE_DATABASE_URL=sqlite:////tmp/communications-route-smoke.db -e RFONE_COMMUNICATIONS_PRODUCTION_ENABLED=1 -e RFONE_COMMUNICATIONS_AI_INTAKE=1 -e RFONE_COMMUNICATIONS_STAGE_TABLE=rfone-communications-production -e RFONE_COMMUNICATIONS_STAGE_IMAGE_BUCKET=rfone-communications-production-images-418674484214-us-east-1 "$IMAGE" /tmp/communications_production_smoke.py
docker push "$IMAGE"
echo "COMMUNICATIONS_PRODUCTION_IMAGE_VERIFIED"
