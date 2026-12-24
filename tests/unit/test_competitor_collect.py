"""Unit tests for competitor_collect tasks."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_WORKERS_DIR = str(Path(__file__).resolve().parents[2] / "workers")
if _WORKERS_DIR not in sys.path:
    sys.path.insert(0, _WORKERS_DIR)

from app.tasks import competitor_collect  # noqa: E402


def test_load_tracked_ids_handles_string_product_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPETITOR_TRACKED_NM_IDS", "999,abc,-1")
    monkeypatch.setenv("COMPETITOR_TRACKED_OZON_IDS", "888")

    ch = MagicMock()
    ch.query.return_value = SimpleNamespace(
        result_rows=[("12345",), ("0",), ("-5",), ("non-numeric",), (None,), (67890,)]
    )

    assert competitor_collect._load_tracked_nm_ids(ch) == [999, 12345, 67890]
    assert competitor_collect._load_tracked_ozon_ids(ch) == [888, 12345, 67890]


def test_build_marts_uses_mutations_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    ch = MagicMock()
    monkeypatch.setattr(competitor_collect, "get_ch_client", lambda: ch)
    monkeypatch.setattr(competitor_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(competitor_collect, "_load", lambda name: f"INSERT {name}")

    res = competitor_collect.build_marts()
    assert res == {"status": "success"}

    delete_calls = [
        c for c in ch.command.call_args_list if "ALTER TABLE" in c.args[0] and "DELETE" in c.args[0]
    ]
    assert len(delete_calls) == 3
    for call in delete_calls:
        assert call.kwargs.get("settings") == {"mutations_sync": 2}


def test_worker_tasks_skip_when_parsing_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COMPETITOR_PARSING_ENABLED", raising=False)
    assert competitor_collect.wb_product_cards()["reason"] == "competitor_parsing_disabled"
    assert competitor_collect.wb_search_results()["reason"] == "competitor_parsing_disabled"
    assert competitor_collect.ozon_product_cards()["reason"] == "competitor_parsing_disabled"
    assert competitor_collect.ym_public_snapshot()["reason"] == "competitor_parsing_disabled"


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym"])
def test_record_crawl_observability_respects_logging_flag(
    monkeypatch: pytest.MonkeyPatch,
    mp: str,
) -> None:
    from datetime import UTC, datetime

    inserted: list[str] = []

    def _fake_insert(table: str, data: object, column_names: object = None) -> None:
        inserted.append(table)

    ch = MagicMock()
    ch.insert.side_effect = _fake_insert
    events = [
        {
            "target_type": "product",
            "target_id": "12345",
            "http_status": 200,
            "outcome": "ok",
            "latency_ms": 120,
            "items_extracted": 1,
            "message": "",
        }
    ]

    monkeypatch.setenv("COMPETITOR_CRAWL_LOGGING_ENABLED", "false")
    competitor_collect._record_crawl_observability(
        ch,
        run_id="run-1",
        marketplace=mp,
        task_name=f"tasks.competitor_collect.{mp}",
        source_tier="public_http",
        started_at=datetime.now(UTC),
        requested_count=1,
        succeeded_count=1,
        failed_count=0,
        status="success",
        error_counts={},
        events=events,
    )
    assert inserted == ["raw_competitor_crawl_runs"]

    inserted.clear()
    monkeypatch.setenv("COMPETITOR_CRAWL_LOGGING_ENABLED", "true")
    competitor_collect._record_crawl_observability(
        ch,
        run_id="run-2",
        marketplace=mp,
        task_name=f"tasks.competitor_collect.{mp}",
        source_tier="public_http",
        started_at=datetime.now(UTC),
        requested_count=1,
        succeeded_count=1,
        failed_count=0,
        status="success",
        error_counts={},
        events=events,
    )
    assert inserted == ["raw_competitor_crawl_runs", "raw_competitor_crawl_logs"]
