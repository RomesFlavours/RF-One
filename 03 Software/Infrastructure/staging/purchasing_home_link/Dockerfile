# syntax=docker/dockerfile:1.4
FROM 418674484214.dkr.ecr.us-east-1.amazonaws.com/rfone-staging-foundation-web:purchasing-evidence-world-20261225-r1
USER root
# One layer: long-lived staging MyRF image is close to Docker max-depth.
RUN --mount=type=bind,source="03 Software/Infrastructure/staging/purchasing_home_link/install_home_link.py",target=/tmp/install_home_link.py,ro \
    python /tmp/install_home_link.py
USER rfone
