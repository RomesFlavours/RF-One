# Additive overlay on the exact image already running in RF1W staging.
# Does NOT copy RF-One app, source domain modules or database models from Git.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG BASE_USER
USER root
WORKDIR "/app/RF-One Web"
COPY . /tmp/myrf-schedule-addon/
RUN cp /tmp/myrf-schedule-addon/myrf_schedule_panel.py ./myrf_schedule_panel.py \
 && cp /tmp/myrf-schedule-addon/myrf_schedule.html ./templates/myrf_schedule.html \
 && PYTHONPATH="/app/RF-One Web:/app/RF-One Data Store:/tmp/myrf-schedule-addon" python -m unittest -v test_myrf_schedule_panel test_home_integration \
 && python /tmp/myrf-schedule-addon/staging_overlay.py \
 && python /tmp/myrf-schedule-addon/home_integration.py \
 && python -m py_compile myrf_schedule_panel.py app.py staging_guard.py \
 && python -c "from staging_guard import allowed_path; assert allowed_path('/myrf/schedule', 'GET') and allowed_path('/myrf/schedule', 'POST') and not allowed_path('/myrf/nonexistent', 'GET')" \
 && python -c "from jinja2 import Environment; from pathlib import Path; [Environment().parse(Path(p).read_text()) for p in ('templates/home.html', 'templates/myrf_schedule.html')]"
USER ${BASE_USER}
