# Two layers only: RF1W base image already has a deep layer chain.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_USER
USER root
WORKDIR "/app/RF-One Web"
COPY . /tmp/rfone-control-center/
RUN cp /tmp/rfone-control-center/control_center_catalog.json ./control_center_catalog.json \
 && cp /tmp/rfone-control-center/control_center_evidence.json ./control_center_evidence.json \
 && cp /tmp/rfone-control-center/control_center_logic.py ./control_center_logic.py \
 && cp /tmp/rfone-control-center/control_center_routes.py ./control_center_routes.py \
 && cp /tmp/rfone-control-center/control_center.html ./templates/control_center.html \
 && mkdir -p tests \
 && cp /tmp/rfone-control-center/test_control_center.py ./tests/test_control_center.py \
 && python /tmp/rfone-control-center/staging_overlay.py \
 && python -m unittest discover -s tests -p "test_control_center.py" -v \
 && python -m py_compile control_center_logic.py control_center_routes.py \
 && python -c "from jinja2 import Environment; from pathlib import Path; Environment().parse(Path('templates/control_center.html').read_text())"
USER ${BASE_USER}
