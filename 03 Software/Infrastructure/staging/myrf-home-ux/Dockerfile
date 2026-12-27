# MyRF UX-only staging overlay on the exact RUNNING RF1W image digest.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_USER
USER root
WORKDIR "/app/RF-One Web"
COPY . /tmp/myrf-ux/
RUN sha256sum "/app/RF-One Data Store/rfone_data_store/models.py" \
                 "/app/RF-One Data Store/rfone_data_store/management_service.py" \
                 "/app/RF-One Data Store/rfone_data_store/attention_service.py" \
                 "/app/RF-One Data Store/rfone_data_store/projects/service.py" \
                 "/app/RF-One Data Store/rfone_data_store/training/service.py" \
                 "/app/RF-One Web/myrf_schedule_panel.py" \
                 "/app/RF-One Web/myrf_connected_sources.py" \
                 "/app/RF-One Web/myrf_operational_collector.py" > /tmp/myrf-ux-sources.sha256 \
 && cp /tmp/myrf-ux/myrf-home-ux.css ./static/css/myrf-home-ux.css \
 && python /tmp/myrf-ux/patch_home.py \
 && sha256sum -c /tmp/myrf-ux-sources.sha256 \
 && PYTHONPATH="/app/RF-One Web:/tmp/myrf-ux" python -m unittest -v test_home \
 && python -m compileall -q /tmp/myrf-ux \
 && echo MYRF_HOME_UX_BUILD_VERIFIED
USER ${BASE_USER}
