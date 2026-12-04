FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt requirements-ingest.txt ./
RUN pip install --no-cache-dir -r requirements-ingest.txt
COPY syncora_ai ./syncora_ai
RUN useradd --create-home appuser && mkdir -p /app/.ingest-state && chown appuser /app/.ingest-state
USER appuser
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health').status==200 else 1)"
CMD ["uvicorn", "syncora_ai.api:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2"]
