FROM python:3.14.10-slim-trixie@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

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

WORKDIR /app/workers
ENV PYTHONPATH=/app/workers:/app/backend:/app \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache

USER app

EXPOSE 9101 9102

CMD ["celery", "-A", "app.celery_app:celery_app", "worker", "--loglevel=INFO", "--concurrency=4", "--queues=etl,wb,ozon,ym,competitor,automation,marketplace_actions,webhooks"]
