"""Worker contract tests for Patterns 2 & 3 from INCIDENT_PATTERNS_AND_CHECKS.md."""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from app.tasks import bidder, ozon_collect, wb_collect, ym_collect
from app.utils.sync_control import reset_rate_limit_budget

from collectors.ym.errors import YmRateLimitError

# ---------------------------------------------------------------------------
# Pattern 3: AST / Registry inspection of ALL rate-limit-retry Celery tasks
# ---------------------------------------------------------------------------


def _tasks_reaching_rate_limit_handler(module_path: Path, module_obj: Any) -> list[str]:
    """Find every @shared_task function in module_path that handles 420/429 retries."""
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    # Build call graph of module-level functions
    func_calls: dict[str, set[str]] = {}
    shared_tasks: list[str] = []

    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        is_task = any(
            (isinstance(dec, ast.Call) and getattr(dec.func, "id", "") == "shared_task")
            or (isinstance(dec, ast.Name) and dec.id == "shared_task")
            for dec in node.decorator_list
        )
        if is_task:
            shared_tasks.append(node.name)
        calls: set[str] = set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                if isinstance(sub.func, ast.Name):
                    calls.add(sub.func.id)
                elif isinstance(sub.func, ast.Attribute):
                    calls.add(sub.func.attr)
        func_calls[node.name] = calls

    targets = {"handle_collector_rate_limit", "_handle_ym_rate_limit"}

    def reaches(fn_name: str, visited: set[str]) -> bool:
        if fn_name in visited:
            return False
        visited.add(fn_name)
        direct = func_calls.get(fn_name, set())
        if direct & targets:
            return True
        return any(reaches(callee, visited) for callee in direct if callee in func_calls)

    return [t for t in shared_tasks if hasattr(module_obj, t) and reaches(t, set())]


@pytest.mark.parametrize(
    ("rel_path", "mod"),
    [
        ("workers/app/tasks/wb_collect.py", wb_collect),
        ("workers/app/tasks/ozon_collect.py", ozon_collect),
        ("workers/app/tasks/ym_collect.py", ym_collect),
    ],
)
def test_all_rate_limit_retry_tasks_accept_date_from_date_to(rel_path: str, mod: Any) -> None:
    root = Path(__file__).resolve().parents[2]
    task_names = _tasks_reaching_rate_limit_handler(root / rel_path, mod)
    assert task_names, f"Expected rate-limit tasks in {rel_path}"
    for tname in task_names:
        fn = getattr(mod, tname)
        sig = inspect.signature(fn)
        params = set(sig.parameters.keys())
        assert "date_from" in params, f"{rel_path}:{tname} missing date_from parameter"
        assert "date_to" in params, f"{rel_path}:{tname} missing date_to parameter"


# ---------------------------------------------------------------------------
# Pattern 3: YM _handle_ym_rate_limit finite retry budget & reset
# ---------------------------------------------------------------------------


def test_ym_handle_rate_limit_enforces_finite_budget_and_resets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeRedis:
        def __init__(self) -> None:
            self.store: dict[str, Any] = {}

        def incr(self, key: str) -> int:
            self.store[key] = int(self.store.get(key, 0)) + 1
            return int(self.store[key])

        def expire(self, key: str, _ttl: int) -> None:
            return None

        def set(self, key: str, val: Any, nx: bool = False, ex: int | None = None) -> bool:
            if nx and key in self.store:
                return False
            self.store[key] = val
            return True

        def delete(self, key: str) -> None:
            self.store.pop(key, None)

    class _FakeCh:
        def command(self, *_a: Any, **_kw: Any) -> None:
            return None

        def insert(self, *_a: Any, **_kw: Any) -> None:
            return None

    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(ym_collect, "_schedule_ym_retry", lambda *_a, **_kw: True)

    redis = _FakeRedis()
    exc = YmRateLimitError("420", endpoint="/v2/reports", retry_after_seconds=60)
    started = datetime.now(UTC)

    res1 = ym_collect._handle_ym_rate_limit(
        _FakeCh(),
        redis,
        exc=exc,
        task_name="tasks.ym_collect.ym_finance_recent",
        run_id="r1",
        started=started,
        source="ym_finance",
        account_id="acc-1",
        total_inserted=0,
        completed_from=None,
        completed_to=None,
        requested_from=date(2026, 12, 1),
        requested_to=date(2026, 12, 10),
        max_retry_attempts=2,
    )
    assert res1["reason"] == "rate_limited_420"
    assert res1["retry_scheduled"] is True
    assert res1["remaining_from"] == "2026-12-01"
    assert res1["remaining_to"] == "2026-12-10"

    ym_collect._handle_ym_rate_limit(
        _FakeCh(),
        redis,
        exc=exc,
        task_name="tasks.ym_collect.ym_finance_recent",
        run_id="r2",
        started=started,
        source="ym_finance",
        account_id="acc-1",
        total_inserted=0,
        completed_from=None,
        completed_to=None,
        requested_from=date(2026, 12, 1),
        requested_to=date(2026, 12, 10),
        max_retry_attempts=2,
    )
    res3 = ym_collect._handle_ym_rate_limit(
        _FakeCh(),
        redis,
        exc=exc,
        task_name="tasks.ym_collect.ym_finance_recent",
        run_id="r3",
        started=started,
        source="ym_finance",
        account_id="acc-1",
        total_inserted=0,
        completed_from=None,
        completed_to=None,
        requested_from=date(2026, 12, 1),
        requested_to=date(2026, 12, 10),
        max_retry_attempts=2,
    )
    assert res3["reason"] == "rate_limit_budget_exhausted"
    assert res3["retry_scheduled"] is False
    assert res3["next_retry_at"] is None

    reset_rate_limit_budget(redis, marketplace="ym", source="ym_finance", account_id="acc-1")
    assert "ratelimit:attempts:ym:ym_finance:acc-1" not in redis.store


# ---------------------------------------------------------------------------
# Pattern 2: Bidder safety guards fail-safe on ClickHouse errors
# ---------------------------------------------------------------------------


def test_bidder_ab_hold_and_margin_guards_raise_on_db_error() -> None:
    class _BrokenCh:
        def query(self, *_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("CH unavailable")

    rule = bidder.BidRule(
        organization_id="org-1",
        rule_id="rule-1",
        marketplace="wb",
        account_id="wb-1",
        campaign_id="camp-1",
        product_id="12345",
        target_cpm=100.0,
        max_cpm=200.0,
        placement="search",
        dry_run=True,
        ab_hold_note_id="note-1",
    )
    with pytest.raises(bidder.BidderDataUnavailableError):
        bidder._is_ab_hold_active(_BrokenCh(), rule, date(2026, 12, 23))
    with pytest.raises(bidder.BidderDataUnavailableError):
        bidder._load_unit_margin_and_check(_BrokenCh(), rule)
    with pytest.raises(bidder.BidderDataUnavailableError):
        bidder._load_turnover_days(_BrokenCh(), rule)
