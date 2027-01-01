# Dedicated autonomous hypothetical management learning preview; no RF1 data store connection.
FROM public.ecr.aws/docker/library/python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY ["03 Software/RF Talent Profiling/standalone/requirements.txt", "/tmp/requirements.txt"]
RUN pip install --no-cache-dir -r /tmp/requirements.txt && useradd --create-home --uid 10001 rftp
COPY --chown=rftp:rftp ["03 Software/RF-One Data Store/rfone_data_store", "/app/engine/rfone_data_store"]
COPY --chown=rftp:rftp ["03 Software/RF Talent Profiling/standalone", "/app/standalone"]
ENV PYTHONPATH=/app/engine:/app/standalone
USER rftp
EXPOSE 8080
CMD ["python", "/app/standalone/app.py"]
