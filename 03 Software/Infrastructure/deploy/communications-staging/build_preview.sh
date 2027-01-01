#!/bin/sh
set -eu
REPO=/tmp/communications-feature
OUT=/tmp/communications-preview
IMAGE=418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web:communications-direct-uat-20270101-r7
mkdir -p "$OUT/templates"
cp "$REPO/03 Software/RF-One Web/communications_routes.py" "$OUT/"
cp "$REPO/03 Software/RF-One Web/review_intake.py" "$OUT/"
cp "$REPO/03 Software/RF-One Web/review_insights.py" "$OUT/"
cp "$REPO/03 Software/RF-One Web/review_guidelines.py" "$OUT/"
cp "$REPO/03 Software/RF-One Web/templates/communications_desk.html" "$OUT/templates/"
cp "$REPO/03 Software/RF-One Web/templates/review_instructions.html" "$OUT/templates/"
cp "$REPO/03 Software/Infrastructure/deploy/communications-staging/preview_app.py" "$OUT/"
cp "$REPO/03 Software/Infrastructure/deploy/communications-staging/preview_base.html" "$OUT/templates/base.html"
cp "$REPO/03 Software/Infrastructure/deploy/communications-staging/preview_smoke.py" "$OUT/"
cat > "$OUT/Dockerfile" <<'DOCKER'
FROM public.ecr.aws/docker/library/python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "Flask>=3.0,<4.0" "boto3>=1.34,<2.0" "gunicorn==23.0.0" "Pillow>=11.0,<13"
COPY communications_routes.py review_intake.py review_insights.py review_guidelines.py preview_app.py preview_smoke.py /app/
COPY templates/ /app/templates/
RUN python -m py_compile /app/communications_routes.py /app/review_intake.py /app/review_insights.py /app/review_guidelines.py /app/preview_app.py /app/preview_smoke.py
ENV PYTHONUNBUFFERED=1 RFONE_STAGING_WORLD_MODE=1 RFONE_COMMUNICATIONS_AI_INTAKE=1 RFONE_COMMUNICATIONS_STAGE_TABLE=rfone-staging-communications-preview RFONE_COMMUNICATIONS_STAGE_IMAGE_BUCKET=rfone-staging-communications-images-418674484214-us-east-1 AWS_REGION=us-east-1
EXPOSE 8080
USER 10001
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "4", "--timeout", "95", "preview_app:app"]
DOCKER
cd "$OUT"
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin 418674484214.dkr.ecr.us-east-1.amazonaws.com
docker build -t "$IMAGE" .
docker run --rm --entrypoint python "$IMAGE" /app/preview_smoke.py
docker push "$IMAGE"
echo "COMMUNICATIONS_DIRECT_PREVIEW_BUILD_PASSED"
