FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY ["03 Software/Organization V2/requirements.txt", "/app/requirements.txt"]
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY ["03 Software/Organization V2/app.py", "/app/app.py"]
COPY ["03 Software/Organization V2/test_app.py", "/app/test_app.py"]
COPY ["03 Software/Organization V2/templates/", "/app/templates/"]
COPY ["03 Software/Organization V2/static/", "/app/static/"]
COPY ["03 Software/Shared UI/brand/logos/rf-one.png", "/app/static/rf-one.png"]
COPY ["07 Tasks/Proposals/RF_2027_PROCESS_CATALOG.json", "/app/catalog.json"]
RUN python -m py_compile /app/app.py && groupadd -r orgapp && useradd -r -g orgapp orgapp && chown -R orgapp:orgapp /app
USER orgapp
EXPOSE 8080
CMD ["gunicorn","--bind","0.0.0.0:8080","--workers","1","--threads","4","--timeout","45","app:app"]
