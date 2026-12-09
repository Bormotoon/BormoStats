#!/usr/bin/env python3
"""In-container ClickHouse bootstrapper and migration runner.

Runs before backend/worker/beat startup inside Docker:
1. Loads ``*_FILE`` secrets into environment.
2. Validates bootstrap environment configuration.
3. Waits for ClickHouse HTTP ``/ping`` readiness (up to 120s).
4. Provisions application ClickHouse database and users via admin credentials.
5. Applies pending ClickHouse SQL migrations as the application user.
6. Verifies the presence of core warehouse contract tables.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import clickhouse_connect

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from common.env_validation import collect_bootstrap_issues  # noqa: E402
from common.file_secrets import load_file_secrets  # noqa: E402
from scripts.provision_clickhouse_users import provision_clickhouse_users  # noqa: E402
from warehouse.apply_migrations import apply_migrations  # noqa: E402

LOGGER = logging.getLogger("docker_migrate")

REQUIRED_TABLES: tuple[str, ...] = (
    "sys_watermarks",
    "sys_task_runs",
    "dim_marketplace",
    "dim_account",
    "dim_product",
    "dim_user",
)


def _configure_logging() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def wait_for_clickhouse(
    host: str,
    port: int,
    *,
    timeout_seconds: float = 120.0,
    retry_interval: float = 2.0,
) -> None:
    """Poll ClickHouse HTTP /ping until it responds with Ok or timeout expires."""
    url = f"http://{host}:{port}/ping"
    deadline = time.monotonic() + timeout_seconds
    attempt = 0
    while True:
        attempt += 1
        try:
            with urlopen(url, timeout=5.0) as response:
                body = response.read().decode("utf-8", errors="replace").strip()
                if response.status == 200 and body.startswith("Ok"):
                    LOGGER.info("ClickHouse ready at %s:%s (attempt=%d)", host, port, attempt)
                    return
        except (URLError, ConnectionError, OSError, TimeoutError) as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    f"Timed out waiting for ClickHouse at {url} after {timeout_seconds:.0f}s: {exc}"
                ) from exc
            LOGGER.info(
                "Waiting for ClickHouse at %s:%s (attempt=%d, remaining=%.0fs)...",
                host,
                port,
                attempt,
                remaining,
            )
            time.sleep(min(retry_interval, max(0.1, remaining)))
            continue

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                f"Timed out waiting for ClickHouse at {url} after {timeout_seconds:.0f}s"
            )
        time.sleep(min(retry_interval, max(0.1, remaining)))


def run_provisioning(ch_host: str, ch_port: int) -> None:
    """Provision ClickHouse database and app users using bootstrap admin credentials."""
    app_db = os.getenv("CH_DB", "mp_analytics")
    app_user = os.getenv("CH_USER", "")
    app_password = os.getenv("CH_PASSWORD", "")
    ro_user = os.getenv("CH_RO_USER", "")
    ro_password = os.getenv("CH_RO_PASSWORD", "")
    admin_user = os.getenv("BOOTSTRAP_CH_ADMIN_USER", "default")
    admin_password = os.getenv("BOOTSTRAP_CH_ADMIN_PASSWORD", "")

    saved_env = {
        key: os.environ.get(key)
        for key in (
            "APP_CH_DB",
            "APP_CH_USER",
            "APP_CH_PASSWORD",
            "APP_CH_RO_USER",
            "APP_CH_RO_PASSWORD",
            "CH_HOST",
            "CH_PORT",
            "CH_USER",
            "CH_PASSWORD",
        )
    }
    try:
        os.environ["APP_CH_DB"] = app_db
        os.environ["APP_CH_USER"] = app_user
        os.environ["APP_CH_PASSWORD"] = app_password
        os.environ["APP_CH_RO_USER"] = ro_user
        os.environ["APP_CH_RO_PASSWORD"] = ro_password
        os.environ["CH_HOST"] = ch_host
        os.environ["CH_PORT"] = str(ch_port)
        os.environ["CH_USER"] = admin_user
        os.environ["CH_PASSWORD"] = admin_password
        LOGGER.info("Provisioning ClickHouse database=%s user=%s", app_db, app_user)
        provision_clickhouse_users()
    finally:
        for key, prev in saved_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev


def verify_required_tables(
    host: str,
    port: int,
    username: str,
    password: str,
    database: str,
) -> None:
    """Verify that core warehouse tables exist after migrations."""
    client = clickhouse_connect.get_client(
        host=host,
        port=port,
        username=username,
        password=password,
        database=database,
    )
    try:
        rows = client.query(
            """
            SELECT name
            FROM system.tables
            WHERE database = %(database)s
              AND name IN %(names)s
            """,
            parameters={
                "database": database,
                "names": REQUIRED_TABLES,
            },
        ).result_rows
        existing = {str(row[0]) for row in rows}
        missing = sorted(set(REQUIRED_TABLES) - existing)
        if missing:
            raise RuntimeError(f"Missing required warehouse tables after migration: {missing}")
        LOGGER.info("Verified %d required warehouse tables.", len(REQUIRED_TABLES))
    finally:
        client.close()


def main() -> int:
    _configure_logging()
    load_file_secrets()

    issues = collect_bootstrap_issues(os.environ)
    if issues:
        LOGGER.error(
            "Критическая ошибка конфигурации окружения / Critical environment configuration error:"
        )
        for issue in issues:
            LOGGER.error("  - %s", issue)
        LOGGER.error(
            "Проверьте файл .env (или запустите scripts/init_env.py) и повторите запуск. / "
            "Check your .env file (or run scripts/init_env.py) and retry."
        )
        return 1

    ch_host = os.getenv("CH_HOST", "clickhouse").strip() or "clickhouse"
    ch_port = int(os.getenv("CH_PORT", "8123"))
    ch_db = os.getenv("CH_DB", "mp_analytics").strip() or "mp_analytics"
    ch_user = os.getenv("CH_USER", "").strip()
    ch_password = os.getenv("CH_PASSWORD", "")

    wait_for_clickhouse(ch_host, ch_port, timeout_seconds=120.0, retry_interval=2.0)
    run_provisioning(ch_host, ch_port)

    os.environ["CH_HOST"] = ch_host
    os.environ["CH_PORT"] = str(ch_port)
    applied = apply_migrations()
    if applied:
        LOGGER.info("Applied %d migration(s): %s", len(applied), ", ".join(applied))
    else:
        LOGGER.info("Database schema is already up to date.")

    verify_required_tables(ch_host, ch_port, ch_user, ch_password, ch_db)
    LOGGER.info("docker_migrate completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
