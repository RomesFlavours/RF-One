# Additive UI/reader registry over exact running RF1W digest.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_USER
USER root
WORKDIR "/app/RF-One Web"
COPY . /tmp/myrf-connections/
RUN sha256sum "/app/RF-One Data Store/rfone_data_store/models.py" \
                 "/app/RF-One Data Store/rfone_data_store/management_service.py" \
                 "/app/RF-One Data Store/rfone_data_store/attention_service.py" \
                 "/app/RF-One Data Store/rfone_data_store/projects/service.py" \
                 "/app/RF-One Data Store/rfone_data_store/training/service.py" > /tmp/myrf-connections-domain-hashes \
 && cp /tmp/myrf-connections/myrf_connected_sources.py ./myrf_connected_sources.py \
 && python /tmp/myrf-connections/patch_stage_connections.py \
 && sha256sum -c /tmp/myrf-connections-domain-hashes \
 && PYTHONPATH="/app/RF-One Web:/app/RF-One Data Store:/tmp/myrf-connections" python -m unittest -v test_connected \
 && python -m py_compile myrf_schedule_panel.py myrf_connected_sources.py app.py \
 && python -c "from jinja2 import Environment; from pathlib import Path; Environment().parse(Path('templates/home.html').read_text())" \
 && echo MYRF_CONNECTED_MODULES_IMAGE_TEST_PASS
USER ${BASE_USER}
