FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY ["03 Software/PurchasingStandalone/requirements.txt", "/app/requirements.txt"]
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY ["03 Software/PurchasingStandalone/", "/app/"]
RUN python -m compileall -q /app && python -m unittest discover -s tests -p test_domain.py && python -m unittest discover -s tests -p test_purchase_order_domain.py
RUN adduser --system --group --uid 10001 purchasing
USER purchasing
EXPOSE 8080
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "4", "--timeout", "60", "app:app"]
