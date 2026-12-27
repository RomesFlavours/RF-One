# Additive MyRF Operations Inbox built over the EXACT current RF1W staging digest.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_USER
USER root
WORKDIR "/app/RF-One Web"
COPY . /tmp/myrf-collector/
RUN sha256sum "/app/RF-One Data Store/rfone_data_store/models.py" \
                  "/app/RF-One Data Store/rfone_data_store/management_service.py" \
                  "/app/RF-One Data Store/rfone_data_store/attention_service.py" \
                  "/app/RF-One Data Store/rfone_data_store/projects/service.py" \
                  "/app/RF-One Data Store/rfone_data_store/training/service.py" > /tmp/myrf-collector-original-sources.sha256 \
 && cp /tmp/myrf-collector/myrf_operational_collector.py ./myrf_operational_collector.py \
 && cp /tmp/myrf-collector/myrf_operations.html ./templates/myrf_operations.html \
 && cp /tmp/myrf-collector/myrf_source_followup.py ./myrf_source_followup.py \
 && python /tmp/myrf-collector/patch_current_stage.py \
 && sha256sum -c /tmp/myrf-collector-original-sources.sha256 \
 && PYTHONPATH="/app/RF-One Web:/app/RF-One Data Store:/tmp/myrf-collector" python -m unittest -v test_collector test_followup \
 && python -m py_compile myrf_operational_collector.py myrf_source_followup.py app.py \
 && python -c "from jinja2 import Environment; from pathlib import Path; [Environment().parse(Path(p).read_text()) for p in ('templates/home.html','templates/management_brief.html','templates/myrf_operations.html')]" \
 && echo MYRF_OPERATIONAL_COLLECTOR_IMAGE_TEST_PASS
USER ${BASE_USER}
