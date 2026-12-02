FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "mistralai-workflows[mistralai]>=3.17.1" "pydantic>=2.14.1" "httpx>=0.28"
COPY apps/worker/src /app/src
ENV PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-m", "worker.entrypoints.worker"]
