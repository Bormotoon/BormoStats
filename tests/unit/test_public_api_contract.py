from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("ADMIN_API_KEY", "test-admin-key")
os.environ.setdefault("CH_USER", "analytics_app")
os.environ.setdefault("CH_PASSWORD", "super-secret-clickhouse-password")
os.environ.setdefault("CH_HOST", "localhost")
os.environ.setdefault("CH_PORT", "8123")
os.environ.setdefault("CH_DB", "mp_analytics")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import app.api.v1.sales as sales_api  # noqa: E402
import app.main as main_module  # noqa: E402
from app.core.deps import get_ch_client  # noqa: E402
from app.main import app, reset_readiness_cache  # noqa: E402

ADMIN_HEADERS = {"X-API-Key": "test-admin-key"}


@pytest.fixture
def client() -> TestClient:
    app.dependency_overrides[get_ch_client] = lambda: object()
    try:
        with TestClient(app, headers=ADMIN_HEADERS) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def test_public_endpoint_rejects_invalid_marketplace_with_standard_error(
    client: TestClient,
) -> None:
    response = client.get("/api/v1/sales/daily", params={"marketplace": "amazon"})

    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    payload = response.json()
    assert payload["detail"] == "validation failed"
    assert payload["error"]["code"] == "validation_error"
    assert any(item["loc"] == "query.marketplace" for item in payload["error"]["details"])


def test_public_endpoint_rejects_too_wide_date_window(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeMetricsService:
        def __init__(self, client: object, cache: object = None) -> None:
            self.client = client

        def sales_daily(self, **kwargs: object) -> list[dict[str, object]]:
            return []

    monkeypatch.setattr(sales_api, "MetricsService", FakeMetricsService)

    ok_response = client.get(
        "/api/v1/sales/daily",
        params={"date_from": "2025-01-01", "date_to": "2026-01-01"},
    )
    assert ok_response.status_code == 200

    response = client.get(
        "/api/v1/sales/daily",
        params={"date_from": "2024-01-01", "date_to": "2026-01-05"},
    )

    assert response.status_code == 422
    assert response.json() == {
        "detail": "date window must not exceed 730 days",
        "error": {
            "code": "validation_error",
            "message": "date window must not exceed 730 days",
            "details": [],
        },
    }


def test_public_endpoint_adds_pagination_and_passes_offset(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    class FakeMetricsService:
        def __init__(self, client: object, cache: object = None) -> None:
            self.client = client

        def sales_daily(self, **kwargs: object) -> list[dict[str, object]]:
            calls.append(dict(kwargs))
            return [
                {"day": "2026-03-01", "product_id": "sku-2"},
                {"day": "2026-03-02", "product_id": "sku-3"},
            ]

    monkeypatch.setattr(sales_api, "MetricsService", FakeMetricsService)

    response = client.get("/api/v1/sales/daily", params={"limit": 1, "offset": 1})

    assert response.status_code == 200
    assert response.json()["items"] == [{"day": "2026-03-01", "product_id": "sku-2"}]
    assert response.json()["pagination"] == {
        "limit": 1,
        "offset": 1,
        "returned": 1,
        "next_offset": 2,
        "has_more": True,
    }
    assert len(calls) == 1
    assert calls[0]["date_from"].isoformat() == response.json()["from"]
    assert calls[0]["date_to"].isoformat() == response.json()["to"]
    assert calls[0]["marketplace"] == ""
    assert calls[0]["account_id"] == ""
    assert calls[0]["limit"] == 2
    assert calls[0]["offset"] == 1


def test_public_endpoint_sanitizes_unhandled_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ExplodingMetricsService:
        def __init__(self, client: object, cache: object = None) -> None:
            self.client = client

        def sales_daily(self, **kwargs: object) -> list[dict[str, object]]:
            raise RuntimeError("db=mp_analytics redis=redis://secret@redis:6379/0")

    monkeypatch.setattr(sales_api, "MetricsService", ExplodingMetricsService)
    app.dependency_overrides[get_ch_client] = lambda: object()
    try:
        with TestClient(app, raise_server_exceptions=False, headers=ADMIN_HEADERS) as test_client:
            response = test_client.get("/api/v1/sales/daily", headers={"X-Request-ID": "sales-500"})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500
    assert response.headers["Cache-Control"] == "no-store"
    assert (
        response.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    )
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Request-ID"] == "sales-500"
    assert response.json() == {
        "detail": "internal server error",
        "error": {
            "code": "internal_error",
            "message": "internal server error",
            "details": [],
        },
    }
    assert "secret@redis" not in response.text


def test_ready_endpoint_sanitizes_dependency_failures_and_logs_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_entries: list[tuple[str, dict[str, object]]] = []

    class FakeLogger:
        def warning(self, event: str, **kwargs: object) -> None:
            log_entries.append((event, dict(kwargs)))

        def info(self, event: str, **kwargs: object) -> None:
            log_entries.append((event, dict(kwargs)))

    class ExplodingClient:
        def query(self, sql: str, **_: object) -> None:
            raise RuntimeError("clickhouse://analytics:secret@clickhouse:8123")

        def close(self) -> None:
            return None

    monkeypatch.setattr(main_module, "LOGGER", FakeLogger())
    reset_readiness_cache()
    app.state.ch_client = ExplodingClient()
    try:
        with TestClient(app) as test_client:
            response = test_client.get("/ready")
    finally:
        app.state.ch_client = None
        reset_readiness_cache()

    assert response.status_code == 503
    assert response.json() == {
        "detail": "service not ready",
        "error": {
            "code": "service_unavailable",
            "message": "service not ready",
            "details": [],
        },
    }
    assert "secret@clickhouse" not in response.text
    assert log_entries[0][0] == "readiness_check_failed"
    assert log_entries[0][1]["service"] == "clickhouse"
    assert "secret@clickhouse" in str(log_entries[0][1]["error"])
