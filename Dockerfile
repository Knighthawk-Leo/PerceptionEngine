# VideoRAG Python services: api, worker, recorder (and the one-shot migrate). CPU only; ffmpeg for proxies.
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY videorag ./videorag
COPY sql ./sql
COPY config ./config
COPY models.json ./models.json

ENTRYPOINT ["python", "-m", "videorag.cli"]
CMD ["serve"]
