# CES_Demo / Takeoff AI - cloud image (Railway, Render, Fly or any Docker host)
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TAKEOFF_DATA_DIR=/data \
    MALLOC_ARENA_MAX=2

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY web ./web
COPY scripts ./scripts

# drawings, database, renders and exports live on the mounted volume
RUN mkdir -p /data
EXPOSE 8000

# one worker: drawings are read one at a time and progress is kept in memory
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
