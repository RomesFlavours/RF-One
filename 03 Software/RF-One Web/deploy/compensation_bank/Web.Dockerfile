ARG BASE
FROM ${BASE}
USER root
COPY ["web/", "/app/RF-One Web/"]
COPY ["store/", "/app/RF-One Data Store/rfone_data_store/payroll_calculation/"]
COPY ["migrations/", "/app/RF-One Data Store/migrations/versions/"]
COPY test_terms.py /tmp/test_terms.py
COPY migrate_adp.py /tmp/migrate_adp.py
RUN PYTHONPATH="/app/RF-One Data Store:/app/Clover Data Explorer:/app/RF-One Web" python /tmp/test_terms.py && python -m compileall -q "/app/RF-One Web/terms_ai_routes.py" "/app/RF-One Web/adp_cost.py" "/app/RF-One Web/adp_archive.py" "/app/RF-One Web/compensation_routes.py"
RUN cd "/app/RF-One Data Store" && alembic heads | grep "^c0adp20261227 (head)$" && test "$(alembic heads | wc -l)" -eq 1
USER rfone
