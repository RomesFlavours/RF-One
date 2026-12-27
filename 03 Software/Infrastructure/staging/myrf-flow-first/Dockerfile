# No cross-domain source replacement. Only MyRF presentation and its HTTP adapter.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_USER
USER root
WORKDIR "/app/RF-One Web"
COPY . /tmp/myrf-flow-first/
RUN sha256sum "/app/RF-One Data Store/rfone_data_store/models.py" \
                  "/app/RF-One Data Store/rfone_data_store/management_service.py" \
                  "/app/RF-One Data Store/rfone_data_store/training/service.py" \
                  "/app/RF-One Data Store/rfone_data_store/projects/service.py" > /tmp/myrf-domain-baseline.sha256 \
 && python /tmp/myrf-flow-first/patch_work_flow.py \
 && sha256sum -c /tmp/myrf-domain-baseline.sha256 \
 && PYTHONPATH="/app/RF-One Web:/app/RF-One Data Store:/tmp/myrf-flow-first" python -m unittest -v test_flow_first \
 && python -m py_compile myrf_schedule_panel.py management_routes.py app.py \
 && python -c "from jinja2 import Environment; from pathlib import Path; [Environment().parse(Path(x).read_text()) for x in ['templates/home.html','templates/myrf_schedule.html','templates/management_brief.html']]" \
 && echo MYRF_FLOW_FIRST_CONTAINER_TEST_PASS
USER ${BASE_USER}
