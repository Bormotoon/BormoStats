# Stage 1: Build frontend on the build host (output is platform-independent static assets)
FROM --platform=$BUILDPLATFORM node:26-alpine@sha256:6f08a523443ddedf52941874c203475b0ad503e859ad70cb26ab8be9a517dbd5 AS frontend-builder

WORKDIR /build

COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# Stage 2: Python runtime
FROM python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /home/app --create-home app \
    && mkdir -p /exports && chown app:app /exports

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir --require-hashes -r requirements.txt

COPY --chown=app:app common/ ./common/
COPY --chown=app:app backend/ ./backend/
COPY --chown=app:app workers/ ./workers/
COPY --chown=app:app collectors/ ./collectors/
COPY --chown=app:app warehouse/ ./warehouse/
COPY --chown=app:app automation/ ./automation/
COPY --chown=app:app scripts/ ./scripts/

# Copy built frontend from stage 1
COPY --from=frontend-builder --chown=app:app /build/dist ./backend/app/ui/dist

WORKDIR /app/backend
ENV PYTHONPATH=/app/backend:/app \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache

USER app

EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips \"${UVICORN_FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}\" --timeout-graceful-shutdown 20"]
