FROM node:22-alpine AS web-build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JOSC_TRANSPORT=http \
    JOSC_HOST=0.0.0.0 \
    JOSC_PORT=8080 \
    JOSC_WEB_DIST=/app/web/dist

WORKDIR /app

# get_fulltext downloads PDFs with system curl first (some publisher front ends
# challenge the Python HTTP client but serve curl); slim images ship without it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
COPY --from=web-build /web/dist ./web/dist
RUN pip install --no-cache-dir ".[server,web,pdf]"

RUN useradd --create-home --uid 10001 josc
RUN mkdir -p /data/search-logs && chown josc:josc /data/search-logs && chmod 700 /data/search-logs
USER josc

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"

CMD ["journal-scout"]
