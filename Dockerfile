# Wellness Pet Hospital data platform (FastAPI + frozen RF V4 model)
# Python 3.11 + scikit-learn 1.6.1 are required by the frozen model artifact.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Bangkok \
    WPH_DATA_DIR=/app/data

WORKDIR /app

COPY requirements.txt requirements-dashboard.txt requirements-postgres.txt ./
RUN pip install -r requirements-postgres.txt

COPY . .

# Non-root user; /app/data is the runtime volume (audit DB, CRM snapshots).
RUN useradd --create-home --uid 1000 wph \
    && mkdir -p /app/data \
    && chown -R wph:wph /app/data
USER wph

EXPOSE 8000
VOLUME ["/app/data"]

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
