# Stage 1: Build static React frontend bundle with esbuild
FROM node:22-slim AS frontend-builder
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci
COPY frontend ./frontend
COPY scripts ./scripts
COPY static/style.css static/hero-bg.jpg ./static/
RUN npm run build

# Stage 2: Production Python + Gunicorn runtime
FROM python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=5000 \
    STORAGE_BACKEND=mongodb \
    ENABLE_SCHEDULER=0 \
    HTTPS=1 \
    TRUST_PROXY=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY run.py seed.py wsgi.py gunicorn.conf.py ./
COPY ward ./ward
COPY scripts ./scripts
COPY static ./static
COPY --from=frontend-builder /build/static/app.js ./static/app.js
COPY --from=frontend-builder /build/static/app.css ./static/app.css
COPY --from=frontend-builder /build/static/app.js.LEGAL.txt ./static/app.js.LEGAL.txt
COPY --from=frontend-builder /build/static/manifest.json ./static/manifest.json
COPY --from=frontend-builder /build/static/dist ./static/dist

RUN useradd --create-home --shell /bin/sh appuser \
    && mkdir -p /app/data/uploads \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"5000\")}/api/health', timeout=4)"

CMD ["sh", "-c", "exec gunicorn -c gunicorn.conf.py wsgi:app"]
