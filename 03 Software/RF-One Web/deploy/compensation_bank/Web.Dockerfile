ARG BASE
FROM ${BASE}
USER 0:0
COPY ["web/", "/app/RF-One Web/"]
COPY ["store/", "/app/RF-One Data Store/rfone_data_store/payroll_calculation/"]
COPY ["migrations/", "/app/RF-One Data Store/migrations/versions/"]
COPY test_terms.py /tmp/test_terms.py
COPY migrate_adp.py /tmp/migrate_adp.py
RUN PYTHONPATH="/app/RF-One Data Store:/app/Clover Data Explorer:/app/RF-One Web" python /tmp/test_terms.py && python -m compileall -q "/app/RF-One Web/terms_ai_routes.py" "/app/RF-One Web/adp_cost.py" "/app/RF-One Web/adp_archive.py" "/app/RF-One Web/compensation_routes.py"
RUN PYTHONPATH="/app/RF-One Data Store:/app/Clover Data Explorer:/app/RF-One Web" python -c 'from alembic.script import ScriptDirectory; s=ScriptDirectory("/app/RF-One Data Store/migrations"); print("MIGRATION_HEADS",s.get_heads()); assert s.get_heads()==["c0adp20261227"]'
USER 0:0
