"""Regression tests for HTTP 500 fixes and structured error logging."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import pytest
import structlog
from app.core.deps import get_ch_client
from app.core.logging import configure_logging
from app.main import app
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
SQL_QUERIES_DIR = REPO_ROOT / "backend" / "app" / "db" / "queries"
ADMIN_HEADERS = {"X-API-Key": "test-admin-key"}


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym", ""])
def test_sales_monthly_sql_safe_for_pyformat_interpolation(marketplace: str) -> None:
    """sales_monthly.sql must not contain bare %Y/%m tokens that crash clickhouse_connect."""
    sql = (SQL_QUERIES_DIR / "sales_monthly.sql").read_text(encoding="utf-8")
    rendered = sql % {
        "date_from": "'2025-12-25'",
        "date_to": "'2026-12-24'",
        "marketplace": f"'{marketplace}'",
        "account_id": "''",
        "organization_id": "'default'",
        "limit": 2000,
        "offset": 0,
    }
    assert "AS month" in rendered
    assert "formatDateTime(toStartOfMonth(s.day), '%Y-%m')" in rendered


def test_no_sql_query_file_has_unescaped_percent_tokens() -> None:
    """Every pyformat .sql file under backend/app/db/queries/ must escape literal %."""
    bad: list[str] = []
    # Match any % not followed by (name)s or another %
    pattern = re.compile(r"%(?!\([A-Za-z0-9_]+\)s|%)")
    for sql_file in sorted(SQL_QUERIES_DIR.glob("*.sql")):
        text = sql_file.read_text(encoding="utf-8")
        if "%(" in text and pattern.search(text):
            bad.append(sql_file.name)
    assert bad == []


@pytest.mark.parametrize(
    "rel_path",
    [
        "backend/app/services/rnp_service.py",
        "backend/app/services/article_economics_service.py",
        "backend/app/services/abc_xyz_service.py",
    ],
)
def test_ym_offer_mapping_subquery_avoids_clickhouse_26_illegal_aggregation(rel_path: str) -> None:
    """ClickHouse 26.3 rejects `max(market_sku) AS market_sku ... WHERE market_sku > 0`."""
    source = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert "max(market_sku) AS market_sku" not in source
    assert re.search(r"max\(market_sku\)\s+AS\s+mapped_(?:market_)?sku", source)


def test_configure_logging_includes_format_exc_info() -> None:
    configure_logging("INFO")
    config = structlog.get_config()
    assert structlog.processors.format_exc_info in config["processors"]


def test_unhandled_exception_logs_request_id_type_and_sanitized_query_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, dict[str, Any]]] = []

    class FakeLogger:
        def exception(self, event: str, **kwargs: Any) -> None:
            captured.append((event, dict(kwargs)))

    monkeypatch.setattr("app.main.LOGGER", FakeLogger())
    monkeypatch.setattr(logging, "getLogger", logging.getLogger)
    app.dependency_overrides[get_ch_client] = lambda: object()
    try:
        with TestClient(app, raise_server_exceptions=False, headers=ADMIN_HEADERS) as client:
            resp = client.get(
                "/api/v1/sales/monthly?marketplace=wb&api_key=super-secret-value",
                headers={"X-Request-ID": "req-500-diag"},
            )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 500
    assert resp.headers["X-Request-ID"] == "req-500-diag"
    assert len(captured) == 1
    event, fields = captured[0]
    assert event == "api_unhandled_exception"
    assert fields["request_id"] == "req-500-diag"
    assert fields["path"] == "/api/v1/sales/monthly"
    assert fields["route"] == "/api/v1/sales/monthly"
    assert fields["exception_type"] == "AttributeError"
    assert fields["query_params"]["marketplace"] == "wb"
    assert fields["query_params"]["api_key"] == "[redacted]"
