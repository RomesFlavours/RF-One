# Extend exact running RF1W staging image, not Git main or a rebuilt shared app.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
WORKDIR "/app/RF-One Web"
COPY control_center_catalog.json ./control_center_catalog.json
COPY control_center_evidence.json ./control_center_evidence.json
COPY control_center_logic.py ./control_center_logic.py
COPY control_center_routes.py ./control_center_routes.py
COPY control_center.html ./templates/control_center.html
COPY test_control_center.py ./tests/test_control_center.py
COPY staging_overlay.py /tmp/staging_overlay.py
RUN python /tmp/staging_overlay.py \
 && python -m unittest discover -s tests -p "test_control_center.py" -v \
 && python -m py_compile control_center_logic.py control_center_routes.py \
 && python -c "from jinja2 import Environment; from pathlib import Path; Environment().parse(Path('templates/control_center.html').read_text())"
