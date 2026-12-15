from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import clickhouse_connect
import pytest
from fastapi.testclient import TestClient
from redis import Redis

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
WORKERS_DIR = ROOT_DIR / "workers"

for path in (BACKEND_DIR, WORKERS_DIR, ROOT_DIR):
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)

from app.db.ch import build_raw_client  # noqa: E402

from warehouse import apply_migrations  # noqa: E402

CLICKHOUSE_IMAGE = (
    "clickhouse/clickhouse-server:26.3.55.2@sha256:"
    "003f61d1adff8e119dbed052d19f48a19e26a97a707aee5ca55c7145cade01a4"
)
REDIS_IMAGE = "redis:8.10.2@sha256:2c2dff791878316e3b083188be0d578423b24813cdda5de0e80ea4f7b3e6bfd6"
TRUNCATE_TABLES = (
    "sys_marketplace_connection",
    "raw_ym_delivered_snapshots",
    "raw_ym_tariff_quotes",
    "raw_ym_order_stats",
    "raw_ym_orders",
    "raw_ym_stocks",
    "raw_ym_prices",
    "raw_ym_offer_mappings",
    "raw_ym_funnel",
    "raw_ym_ads",
    "raw_ym_finance",
    "raw_ym_netting_bonuses",
    "raw_ym_marketplace_services",
    "raw_ym_campaigns",
    "sys_watermarks",
    "sys_task_runs",
    "dim_product",
    "raw_wb_sales",
    "raw_wb_orders",
    "raw_wb_stocks",
    "raw_wb_warehouses",
    "raw_wb_funnel_daily",
    "raw_ozon_postings",
    "raw_ozon_posting_items",
    "raw_ozon_stocks",
    "raw_ozon_warehouses",
    "raw_ozon_ads_daily",
    "raw_ozon_finance_ops",
    "raw_ozon_realization_reports",
    "raw_ozon_sku_ad_reports",
    "raw_ozon_cis_buyouts",
    "raw_ozon_campaigns",
    "raw_ozon_funnel_import",
    "sys_ozon_report_jobs",
    "stg_sales",
    "dim_user_credential",
    "sys_user_session",
    "stg_orders",
    "stg_stocks",
    "stg_funnel_daily",
    "stg_ads_daily",
    "stg_finance_ops",
    "mrt_sales_daily",
    "mrt_stock_daily",
    "mrt_funnel_daily",
    "mrt_ads_daily",
    "mrt_price_current",
    "dim_offer_cost",
    "dim_price_rule",
    "hist_objects",
    "hist_commits",
    "hist_refs",
    "hist_changes",
    "fct_review",
    "sys_review_reply",
    "dim_review_settings",
    "dim_review_template",
    "sys_review_sync",
    "raw_wb_ads_daily",
    "raw_wb_sales_report",
    "raw_ozon_finance_balance",
    "raw_marketplace_balance",
    "mrt_finance_daily",
    "mrt_pnl_monthly",
    "mrt_profit_daily",
    "mrt_supply_planning_daily",
    "mrt_ad_performance_daily",
    "mrt_abc_xyz_analysis",
    "sys_sync_settings",
    "dim_ad_campaign",
    "dim_ad_rule",
    "dim_additional_expense",
    "sys_bridge_connection",
    "dim_offer_cost_history",
)


@dataclass(frozen=True)
class IntegrationEnv:
    ch_host: str
    ch_port: int
    ch_user: str
    ch_password: str
    ch_db: str
    redis_url: str
    admin_api_key: str

    def ch_client(self) -> clickhouse_connect.driver.Client:
        return build_raw_client(
            host=self.ch_host,
            port=self.ch_port,
            username=self.ch_user,
            password=self.ch_password,
            database=self.ch_db,
        )

    def redis_client(self) -> Redis:
        return Redis.from_url(self.redis_url)


def _clean_subprocess_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if len(k) + len(v) < 32768}


def _run_command(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        check=True,
        env=_clean_subprocess_env(),
    )


def _remove_container(name: str) -> None:
    subprocess.run(
        ["docker", "rm", "-f", name],
        check=False,
        capture_output=True,
        text=True,
        env=_clean_subprocess_env(),
    )


def _published_port(container_name: str, container_port: str) -> int:
    output = _run_command("docker", "port", container_name, container_port).stdout.strip()
    return int(output.rsplit(":", maxsplit=1)[1])


def _wait_for_clickhouse(host: str, port: int) -> None:
    deadline = time.monotonic() + 90
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/ping", timeout=5.0) as response:
                if response.read().decode("utf-8").strip().startswith("Ok"):
                    return
        except Exception as exc:  # pragma: no cover - best-effort wait loop
            last_error = exc
            time.sleep(1)
    raise RuntimeError(f"ClickHouse did not become ready: {last_error}")


def _wait_for_redis(redis_url: str) -> None:
    deadline = time.monotonic() + 30
    client = Redis.from_url(redis_url)
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if client.ping():
                return
        except Exception as exc:  # pragma: no cover - best-effort wait loop
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"Redis did not become ready: {last_error}")


def _provision_clickhouse_app_user(
    env: IntegrationEnv,
    admin_user: str,
    admin_password: str,
) -> None:
    admin_client = clickhouse_connect.get_client(
        host=env.ch_host,
        port=env.ch_port,
        username=admin_user,
        password=admin_password,
        database="default",
    )
    try:
        quoted_db = f"`{env.ch_db}`"
        quoted_user = f"`{env.ch_user}`"
        admin_client.command(f"CREATE DATABASE IF NOT EXISTS {quoted_db}")
        admin_client.command(
            f"CREATE USER IF NOT EXISTS {quoted_user} "
            "IDENTIFIED WITH plaintext_password BY %(password)s",
            parameters={"password": env.ch_password},
        )
        admin_client.command(f"GRANT ALL ON {quoted_db}.* TO {quoted_user}")
    finally:
        admin_client.close()


def _runtime_env_values(env: IntegrationEnv) -> dict[str, str]:
    return {
        "ADMIN_API_KEY": env.admin_api_key,
        "CH_HOST": env.ch_host,
        "CH_PORT": str(env.ch_port),
        "CH_USER": env.ch_user,
        "CH_PASSWORD": env.ch_password,
        "CH_DB": env.ch_db,
        "REDIS_URL": env.redis_url,
        "WB_TOKEN_STATISTICS": "integration-wb-statistics-token",
        "WB_TOKEN_ANALYTICS": "integration-wb-analytics-token",
        "OZON_CLIENT_ID": "integration-ozon-client-id",
        "OZON_API_KEY": "integration-ozon-api-key",
        "OZON_PERF_CLIENT_ID": "integration-ozon-perf-client",
        "OZON_PERF_CLIENT_SECRET": "integration-ozon-perf-secret",
        "OZON_POSTINGS_SCHEMAS": "fbs,fbo",
    }


@contextmanager
def _runtime_env_scope(env: IntegrationEnv) -> Iterator[None]:
    previous = {key: os.environ.get(key) for key in _runtime_env_values(env)}
    os.environ.update(_runtime_env_values(env))
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture(scope="session")
def integration_env() -> IntegrationEnv:
    suffix = uuid4().hex[:8]
    clickhouse_name = f"marketplace-it-clickhouse-{suffix}"
    redis_name = f"marketplace-it-redis-{suffix}"
    admin_user = "bootstrap_admin"
    admin_password = "bootstrap-secret-password"
    env = IntegrationEnv(
        ch_host="127.0.0.1",
        ch_port=0,
        ch_user="analytics_app",
        ch_password="integration-clickhouse-password",
        ch_db=f"mp_analytics_it_{suffix}",
        redis_url="",
        admin_api_key="integration-admin-key",
    )

    try:
        _run_command(
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            clickhouse_name,
            "--memory",
            "2g",
            "--cpus",
            "2",
            "-e",
            f"CLICKHOUSE_USER={admin_user}",
            "-e",
            f"CLICKHOUSE_PASSWORD={admin_password}",
            "-e",
            f"CLICKHOUSE_DB={env.ch_db}",
            "-e",
            "CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1",
            "-p",
            "127.0.0.1::8123",
            os.getenv("BORMOSTATS_IT_CLICKHOUSE_IMAGE", CLICKHOUSE_IMAGE),
        )
        _run_command(
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            redis_name,
            "--memory",
            "256m",
            "--cpus",
            "0.5",
            "-p",
            "127.0.0.1::6379",
            os.getenv("BORMOSTATS_IT_REDIS_IMAGE", REDIS_IMAGE),
            "redis-server",
            "--appendonly",
            "no",
            "--save",
            "",
        )

        clickhouse_port = _published_port(clickhouse_name, "8123/tcp")
        redis_port = _published_port(redis_name, "6379/tcp")
        prepared_env = IntegrationEnv(
            ch_host="127.0.0.1",
            ch_port=clickhouse_port,
            ch_user=env.ch_user,
            ch_password=env.ch_password,
            ch_db=env.ch_db,
            redis_url=f"redis://127.0.0.1:{redis_port}/15",
            admin_api_key=env.admin_api_key,
        )

        _wait_for_clickhouse(prepared_env.ch_host, prepared_env.ch_port)
        _wait_for_redis(prepared_env.redis_url)
        _provision_clickhouse_app_user(prepared_env, admin_user, admin_password)

        with _runtime_env_scope(prepared_env):
            apply_migrations.apply_migrations()
        yield prepared_env
    finally:
        _remove_container(clickhouse_name)
        _remove_container(redis_name)


@pytest.fixture()
def integration_runtime(integration_env: IntegrationEnv) -> IntegrationEnv:
    from app.core.config import get_settings
    from app.core.deps import close_ch_client
    from app.main import app, reset_readiness_cache
    from app.utils.runtime import get_ch_client, get_redis_client

    with _runtime_env_scope(integration_env):
        get_settings.cache_clear()
        close_ch_client(app)
        reset_readiness_cache()
        get_ch_client.cache_clear()
        get_redis_client.cache_clear()

        ch_client = integration_env.ch_client()
        redis_client = integration_env.redis_client()
        try:
            redis_client.flushdb()
            for table_name in TRUNCATE_TABLES:
                ch_client.command(f"TRUNCATE TABLE {table_name}")
        finally:
            redis_client.close()
            ch_client.close()

        yield integration_env

        get_settings.cache_clear()
        close_ch_client(app)
        reset_readiness_cache()
        get_ch_client.cache_clear()
        get_redis_client.cache_clear()


@pytest.fixture()
def api_client(integration_runtime: IntegrationEnv) -> TestClient:
    from app.core.config import get_settings
    from app.core.deps import get_app_settings, get_ch_client
    from app.main import app

    ch_client = integration_runtime.ch_client()
    settings = get_settings()
    app.dependency_overrides[get_ch_client] = lambda: ch_client
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.state.ch_client = ch_client  # used by the audit middleware

    try:
        # The app's rate limiter survives across TestClient lifetimes. Give each
        # independent test its own documentation-range client address, without
        # relaxing the production rate limit or bypassing the middleware.
        client_host = f"2001:db8::{uuid4().hex[:4]}:{uuid4().hex[:4]}"
        with TestClient(
            app,
            headers={"X-API-Key": integration_runtime.admin_api_key},
            client=(client_host, 50000),
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.state.ch_client = None
        ch_client.close()
