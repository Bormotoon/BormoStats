#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$(realpath -m -- "${ENV_FILE:-$ROOT_DIR/.env}")"
COMPOSE_FILE="$ROOT_DIR/infra/docker/docker-compose.yml"
PYTHON_BIN="python3"
if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Environment file not found: $ENV_FILE" >&2
  echo "Run 'make init' or 'make up' first." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
export APP_ENV_FILE="$(realpath -- "$ENV_FILE")"

STACK_NAME="${STACK_NAME:-bormostats}"
BACKEND_TLS_HOST_PORT="${BACKEND_TLS_HOST_PORT:-18443}"

compose_cmd() {
  docker compose --project-name "$STACK_NAME" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

echo "[1/6] Validating environment configuration..."
if command -v "$PYTHON_BIN" >/dev/null 2>&1 && "$PYTHON_BIN" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
  "$PYTHON_BIN" "$ROOT_DIR/scripts/check_tokens.py" --skip-api
else
  compose_cmd run --rm --no-deps backend python /app/scripts/check_tokens.py --skip-api
fi

echo "[2/6] Pre-upgrade backup check..."
CH_RUNNING="$(compose_cmd ps --status running --quiet clickhouse 2>/dev/null || true)"
if [[ -n "$CH_RUNNING" && "${SKIP_BACKUP:-0}" != "1" ]]; then
  echo "ClickHouse is running; creating pre-upgrade backup..."
  ENV_FILE="$ENV_FILE" bash "$ROOT_DIR/scripts/backup.sh"
elif [[ "${SKIP_BACKUP:-0}" == "1" ]]; then
  echo "Skipping pre-upgrade backup because SKIP_BACKUP=1."
else
  echo "ClickHouse is not running; skipping backup."
fi

echo "[3/6] Updating container images..."
if [[ -n "${BORMOSTATS_IMAGE:-}" || -n "${BACKEND_IMAGE:-}" || -n "${WORKER_IMAGE:-}" ]]; then
  compose_cmd pull
else
  if ! compose_cmd build; then
    echo "docker compose build failed; retrying with classic builder fallback..."
    COMPOSE_DOCKER_CLI_BUILD=0 DOCKER_BUILDKIT=0 compose_cmd build
  fi
fi

echo "[4/6] Running database migrations via migrator..."
compose_cmd run --rm migrator

echo "[5/6] Restarting services..."
compose_cmd up -d --remove-orphans

echo "[6/6] Waiting for /health/ready..."
READY_URL="https://127.0.0.1:${BACKEND_TLS_HOST_PORT}/ready"
TIMEOUT_SECONDS="${UPGRADE_READY_TIMEOUT:-120}"
STARTED_AT="$(date +%s)"
while true; do
  if command -v curl >/dev/null 2>&1; then
    if curl -fsSk --max-time 5 "$READY_URL" >/dev/null 2>&1; then
      break
    fi
  elif command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    if "$PYTHON_BIN" - "$READY_URL" <<'PY' 2>/dev/null
import ssl
import sys
import urllib.request

ctx = ssl._create_unverified_context()
with urllib.request.urlopen(sys.argv[1], timeout=5.0, context=ctx) as resp:
    if resp.status != 200:
        raise SystemExit(1)
PY
    then
      break
    fi
  else
    if compose_cmd exec -T backend python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=5).read()" >/dev/null 2>&1; then
      break
    fi
  fi

  NOW="$(date +%s)"
  if (( NOW - STARTED_AT >= TIMEOUT_SECONDS )); then
    echo "Timed out waiting for readiness endpoint: $READY_URL" >&2
    compose_cmd ps
    exit 1
  fi
  sleep 2
done

echo ""
echo "Обновление BormoStats успешно завершено! / BormoStats upgrade completed successfully!"
echo "UI: https://${TLS_SERVER_NAME:-localhost}:${BACKEND_TLS_HOST_PORT}/ui/"
