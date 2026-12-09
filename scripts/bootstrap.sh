#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$(realpath -m -- "${ENV_FILE:-$ROOT_DIR/.env}")"
COMPOSE_FILE="$ROOT_DIR/infra/docker/docker-compose.yml"
NGINX_CERT_DIR="$ROOT_DIR/infra/nginx/certs"
PYTHON_BIN="python3"

if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
fi

compose_cmd() {
  docker compose --project-name "$STACK_NAME" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

ensure_proxy_tls_certs() {
  NGINX_CERT_DIR="$NGINX_CERT_DIR" bash "$ROOT_DIR/scripts/gen_tls_cert.sh"
}

run_init_env() {
  if command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    "$PYTHON_BIN" "$ROOT_DIR/scripts/init_env.py" --env "${ENV:-dev}" --output "$ENV_FILE"
  else
    local env_dir env_base
    env_dir="$(dirname "$ENV_FILE")"
    env_base="$(basename "$ENV_FILE")"
    mkdir -p "$env_dir"
    docker run --rm \
      -v "$ROOT_DIR:/app:ro" \
      -v "$env_dir:/envdir" \
      -w /app \
      python:3.14.10-slim-trixie \
      python3 /app/scripts/init_env.py --env "${ENV:-dev}" --output "/envdir/$env_base"
  fi
}

run_check_tokens() {
  local need_httpx=1
  local arg
  for arg in "$@"; do
    if [[ "$arg" == "--skip-api" ]]; then
      need_httpx=0
      break
    fi
  done

  if command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    if [[ "$need_httpx" == "0" ]]; then
      if "$PYTHON_BIN" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
        "$PYTHON_BIN" "$ROOT_DIR/scripts/check_tokens.py" "$@"
        return
      fi
    elif "$PYTHON_BIN" -c "import httpx" >/dev/null 2>&1; then
      "$PYTHON_BIN" "$ROOT_DIR/scripts/check_tokens.py" "$@"
      return
    fi
  fi
  compose_cmd run --rm --no-deps backend python /app/scripts/check_tokens.py "$@"
}

wait_for_service() {
  local service="$1"
  local timeout_seconds="$2"
  local started_at now container_id status

  started_at="$(date +%s)"
  while true; do
    container_id="$(compose_cmd ps -q "$service" || true)"
    if [[ -n "$container_id" ]]; then
      status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container_id")"
      if [[ "$status" == "healthy" || "$status" == "running" ]]; then
        echo "Service '$service' is $status"
        return 0
      fi
    fi

    now="$(date +%s)"
    if (( now - started_at >= timeout_seconds )); then
      echo "Timed out waiting for service '$service' health"
      compose_cmd ps
      return 1
    fi
    sleep 2
  done
}

check_host_port_conflict() {
  local host_port="$1"
  local service_name="$2"
  local conflicts=()
  local name ports project

  while IFS=$'\t' read -r name ports; do
    [[ -z "$name" ]] && continue
    [[ "$ports" == *":${host_port}->"* ]] || continue

    project="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$name" 2>/dev/null || true)"
    if [[ "$project" == "$STACK_NAME" ]]; then
      continue
    fi
    conflicts+=("$name [$ports]")
  done < <(docker ps --format '{{.Names}}\t{{.Ports}}')

  if (( ${#conflicts[@]} > 0 )); then
    echo "Host port ${host_port} for ${service_name} is already used by:"
    printf ' - %s\n' "${conflicts[@]}"
    echo "Pick another port in .env and retry."
    return 1
  fi
}

print_setup_banner_if_needed() {
  local tls_port server_name setup_url response
  tls_port="${BACKEND_TLS_HOST_PORT:-18443}"
  server_name="${TLS_SERVER_NAME:-localhost}"
  setup_url="https://127.0.0.1:${tls_port}/api/v1/auth/setup"
  response=""

  if command -v curl >/dev/null 2>&1; then
    response="$(curl -fsSk --max-time 3 "$setup_url" 2>/dev/null || true)"
  elif command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    response="$("$PYTHON_BIN" - "$setup_url" <<'PY' 2>/dev/null || true
import ssl
import sys
import urllib.request

ctx = ssl._create_unverified_context()
with urllib.request.urlopen(sys.argv[1], timeout=3.0, context=ctx) as resp:
    print(resp.read().decode("utf-8", errors="replace"))
PY
)"
  fi

  if [[ "$response" == *'"required":true'* || "$response" == *'"required": true'* ]]; then
    echo ""
    echo "╔══════════════════════════════════════════════════════════════════════════╗"
    echo "║  ПЕРВЫЙ ЗАПУСК BORMOSTATS: СОЗДАНИЕ АККАУНТА ВЛАДЕЛЬЦА                   ║"
    echo "╠══════════════════════════════════════════════════════════════════════════╣"
    echo "║  1. Откройте веб-интерфейс в браузере:                                   ║"
    echo "║     https://${server_name}:${tls_port}/ui/"
    echo "║  2. Если браузер предупредит о самоподписанном сертификате — нажмите     ║"
    echo "║     «Дополнительно» -> «Перейти на сайт» (это локальный HTTPS-ключ).     ║"
    echo "║  3. Вставьте ключ установки (ADMIN_API_KEY из файла .env):               ║"
    echo "║     ${ADMIN_API_KEY:-<см. ADMIN_API_KEY в .env>}"
    echo "╚══════════════════════════════════════════════════════════════════════════╝"
    echo ""
  fi
}

if [[ ! -f "$ENV_FILE" ]]; then
  run_init_env
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
export APP_ENV_FILE="$(realpath -- "$ENV_FILE")"

STACK_NAME="${STACK_NAME:-bormostats}"
BACKEND_HOST_PORT="${BACKEND_HOST_PORT:-18080}"
BACKEND_TLS_HOST_PORT="${BACKEND_TLS_HOST_PORT:-18443}"
METABASE_HOST_PORT="${METABASE_HOST_PORT:-13000}"
BOOTSTRAP_CH_PORT="${BOOTSTRAP_CH_PORT:-${CH_HTTP_HOST_PORT:-18123}}"

echo "Validating required secrets and runtime config..."
run_check_tokens --skip-api

ensure_proxy_tls_certs

check_host_port_conflict "$BACKEND_HOST_PORT" "proxy-http"
check_host_port_conflict "$BACKEND_TLS_HOST_PORT" "proxy-https"
check_host_port_conflict "$METABASE_HOST_PORT" "metabase"
check_host_port_conflict "$BOOTSTRAP_CH_PORT" "clickhouse-http"

echo "Starting infrastructure services..."
if ! compose_cmd up -d --build clickhouse redis; then
  echo "docker compose build failed; retrying with classic builder fallback..."
  COMPOSE_DOCKER_CLI_BUILD=0 DOCKER_BUILDKIT=0 compose_cmd up -d --build clickhouse redis || compose_cmd up -d clickhouse redis
fi

wait_for_service clickhouse 180
wait_for_service redis 120

echo "Provisioning ClickHouse users and applying migrations via migrator..."
if ! compose_cmd run --rm --build migrator; then
  echo "migrator build failed; retrying with classic builder fallback..."
  COMPOSE_DOCKER_CLI_BUILD=0 DOCKER_BUILDKIT=0 compose_cmd run --rm --build migrator || compose_cmd run --rm migrator
fi

echo "Starting application services..."
if ! compose_cmd up -d --build backend worker beat metabase proxy; then
  echo "docker compose build failed; retrying with classic builder fallback..."
  COMPOSE_DOCKER_CLI_BUILD=0 DOCKER_BUILDKIT=0 compose_cmd up -d --build backend worker beat metabase proxy || compose_cmd up -d backend worker beat metabase proxy
fi

wait_for_service backend 180
wait_for_service worker 180
wait_for_service beat 180
wait_for_service proxy 180

echo "Running API token smoke checks..."
if [[ "${BOOTSTRAP_SKIP_TOKEN_CHECKS:-0}" == "1" ]]; then
  echo "Skipping outbound API smoke checks because BOOTSTRAP_SKIP_TOKEN_CHECKS=1."
else
  if ! run_check_tokens; then
    echo "Warning: marketplace API checks failed; configure credentials and run make check-tokens."
  fi
fi

echo "Running backend health checks..."
if command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  "$PYTHON_BIN" - <<'PY'
import json
import os
import ssl
import time
import urllib.request
from urllib.error import URLError


def check(url: str, *, insecure_tls: bool = False) -> None:
    attempts = 15
    delay_seconds = 2.0
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            context = ssl._create_unverified_context() if insecure_tls else None
            with urllib.request.urlopen(url, timeout=15.0, context=context) as response:
                if response.status != 200:
                    raise RuntimeError(f"{url} returned status={response.status}")
                payload = json.loads(response.read().decode("utf-8"))
                print(f"{url} -> {payload}")
                return
        except (URLError, ConnectionError, RuntimeError) as exc:
            last_error = exc
            if attempt == attempts:
                break
            time.sleep(delay_seconds)
    raise RuntimeError(f"health check failed for {url}: {last_error}")


backend_port = os.getenv("BACKEND_HOST_PORT", "18080")
backend_tls_port = os.getenv("BACKEND_TLS_HOST_PORT", "18443")
check(f"http://localhost:{backend_port}/health", insecure_tls=True)
check(f"https://localhost:{backend_tls_port}/ready", insecure_tls=True)
PY
else
  curl -fsSk "http://localhost:${BACKEND_HOST_PORT}/health" >/dev/null
  curl -fsSk "https://localhost:${BACKEND_TLS_HOST_PORT}/ready" >/dev/null
fi

print_setup_banner_if_needed
echo "Bootstrap finished successfully."
