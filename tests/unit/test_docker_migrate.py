"""Unit tests for scripts/docker_migrate.py."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from scripts import docker_migrate


def _valid_env() -> dict[str, str]:
    return {
        "APP_ENV": "prod",
        "BOOTSTRAP_CH_ADMIN_USER": "bormostats_admin",
        "BOOTSTRAP_CH_ADMIN_PASSWORD": "strong-admin-password-123",
        "CH_HOST": "clickhouse",
        "CH_PORT": "8123",
        "CH_DB": "mp_analytics",
        "CH_USER": "bormostats_app",
        "CH_PASSWORD": "strong-app-password-123",
        "REDIS_PASSWORD": "strong-redis-password-123",
        "ADMIN_API_KEY": "strong-admin-api-key-1234567890",
        "WEBHOOK_SECRET_KEY": "strong-webhook-secret-1234567890",
    }


def test_main_fails_on_invalid_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CH_PASSWORD", raising=False)
    monkeypatch.delenv("BOOTSTRAP_CH_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("CH_USER", "default")

    assert docker_migrate.main() == 1


def test_wait_for_clickhouse_retries_then_succeeds() -> None:
    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.read.return_value = b"Ok.\n"
    ok_ctx = MagicMock()
    ok_ctx.__enter__.return_value = ok_resp
    ok_ctx.__exit__.return_value = False

    with (
        patch.object(
            docker_migrate,
            "urlopen",
            side_effect=[OSError("connection refused"), ok_ctx],
        ) as mock_urlopen,
        patch.object(docker_migrate.time, "sleep") as mock_sleep,
    ):
        docker_migrate.wait_for_clickhouse(
            "clickhouse",
            8123,
            timeout_seconds=10.0,
            retry_interval=1.0,
        )

    assert mock_urlopen.call_count == 2
    assert mock_sleep.call_count == 1


def test_wait_for_clickhouse_times_out() -> None:
    with (
        patch.object(docker_migrate, "urlopen", side_effect=OSError("down")),
        patch.object(docker_migrate.time, "sleep"),
        patch.object(docker_migrate.time, "monotonic", side_effect=[0.0, 11.0]),
        pytest.raises(RuntimeError, match="Timed out waiting for ClickHouse"),
    ):
        docker_migrate.wait_for_clickhouse("clickhouse", 8123, timeout_seconds=10.0)


def test_main_runs_full_sequence(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _valid_env().items():
        monkeypatch.setenv(key, value)

    call_order: list[str] = []

    def fake_wait(host: str, port: int, **_kwargs: object) -> None:
        assert host == "clickhouse"
        assert port == 8123
        call_order.append("wait")

    def fake_provision() -> None:
        import os

        assert os.environ["CH_USER"] == "bormostats_admin"
        assert os.environ["APP_CH_USER"] == "bormostats_app"
        call_order.append("provision")

    def fake_apply() -> list[str]:
        import os

        assert os.environ["CH_USER"] == "bormostats_app"
        call_order.append("migrate")
        return ["0001_init", "0062_system_tables_ttl"]

    fake_client = MagicMock()
    fake_client.query.return_value.result_rows = [(t,) for t in docker_migrate.REQUIRED_TABLES]

    with (
        patch.object(docker_migrate, "wait_for_clickhouse", side_effect=fake_wait),
        patch.object(docker_migrate, "provision_clickhouse_users", side_effect=fake_provision),
        patch.object(docker_migrate, "apply_migrations", side_effect=fake_apply),
        patch.object(docker_migrate.clickhouse_connect, "get_client", return_value=fake_client),
    ):
        rc = docker_migrate.main()

    assert rc == 0
    assert call_order == ["wait", "provision", "migrate"]
    fake_client.close.assert_called_once()


def test_verify_required_tables_raises_when_missing() -> None:
    fake_client = MagicMock()
    fake_client.query.return_value.result_rows = [("sys_watermarks",)]

    with (
        patch.object(docker_migrate.clickhouse_connect, "get_client", return_value=fake_client),
        pytest.raises(RuntimeError, match="Missing required warehouse tables"),
    ):
        docker_migrate.verify_required_tables("clickhouse", 8123, "u", "p", "mp_analytics")

    fake_client.close.assert_called_once()
