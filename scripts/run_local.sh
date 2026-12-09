#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$(realpath -m -- "${ENV_FILE:-$ROOT_DIR/.env}")"
export ENV_FILE
COMPOSE_FILE="$ROOT_DIR/infra/docker/docker-compose.yml"
PYTHON_BIN="python3"
if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
fi

# 1. Create .env from the selected environment template if missing
if [[ ! -f "$ENV_FILE" ]]; then
  # A fresh stack needs database users and migrations, not just compose up.
  exec bash "$ROOT_DIR/scripts/bootstrap.sh"
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
export APP_ENV_FILE="$(realpath -- "$ENV_FILE")"

if command -v "$PYTHON_BIN" >/dev/null 2>&1 && "$PYTHON_BIN" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
  "$PYTHON_BIN" "$ROOT_DIR/scripts/check_tokens.py" --skip-api
else
  docker compose \
    --project-name "${STACK_NAME:-bormostats}" \
    --env-file "$ENV_FILE" \
    -f "$COMPOSE_FILE" \
    run --rm --no-deps backend python /app/scripts/check_tokens.py --skip-api
fi

# An initialized .env can still belong to a new stack (make init; make up).
# Inspect only this project's database container; bootstrap is the first-run path.
DB_CONTAINER="$(docker compose --project-name "${STACK_NAME:-bormostats}" \
  --env-file "$ENV_FILE" -f "$COMPOSE_FILE" ps --all --quiet clickhouse)"
if [[ -z "$DB_CONTAINER" ]]; then
  exec bash "$ROOT_DIR/scripts/bootstrap.sh"
fi

# 2. Generate TLS certs for nginx (required for proxy)
bash "$ROOT_DIR/scripts/gen_tls_cert.sh"

# 3. Build and start everything (migrator runs automatically before backend/worker/beat)
echo "Starting BormoStats..."
docker compose \
  --project-name "${STACK_NAME:-bormostats}" \
  --env-file "$ENV_FILE" \
  -f "$COMPOSE_FILE" \
  up -d --build

echo ""
echo "================================================"
echo "  BormoStats is starting up"
echo "  UI:  https://${TLS_SERVER_NAME:-localhost}:${BACKEND_TLS_HOST_PORT:-18443}/ui/"
echo "  (http://localhost:${BACKEND_HOST_PORT:-18080} redirects to HTTPS)"
echo "================================================"

# 4. If owner account has not been created yet, display the setup key for the entrepreneur
SETUP_URL="https://127.0.0.1:${BACKEND_TLS_HOST_PORT:-18443}/api/v1/auth/setup"
SETUP_RESPONSE=""
if command -v curl >/dev/null 2>&1; then
  SETUP_RESPONSE="$(curl -fsSk --max-time 2 "$SETUP_URL" 2>/dev/null || true)"
fi
if [[ "$SETUP_RESPONSE" == *'"required":true'* || "$SETUP_RESPONSE" == *'"required": true'* ]]; then
  echo ""
  echo "╔══════════════════════════════════════════════════════════════════════════╗"
  echo "║  ПЕРВЫЙ ЗАПУСК BORMOSTATS: СОЗДАНИЕ АККАУНТА ВЛАДЕЛЬЦА                   ║"
  echo "╠══════════════════════════════════════════════════════════════════════════╣"
  echo "║  1. Откройте веб-интерфейс в браузере:                                   ║"
  echo "║     https://${TLS_SERVER_NAME:-localhost}:${BACKEND_TLS_HOST_PORT:-18443}/ui/"
  echo "║  2. Если браузер предупредит о самоподписанном сертификате — нажмите     ║"
  echo "║     «Дополнительно» -> «Перейти на сайт» (это локальный HTTPS-ключ).     ║"
  echo "║  3. Вставьте ключ установки (ADMIN_API_KEY из файла .env):               ║"
  echo "║     ${ADMIN_API_KEY:-<см. ADMIN_API_KEY в .env>}"
  echo "╚══════════════════════════════════════════════════════════════════════════╝"
  echo ""
fi
