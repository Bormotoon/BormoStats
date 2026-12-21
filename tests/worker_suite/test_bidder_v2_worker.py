"""Worker suite tests for Bidder v2, safety, Ozon/WB/YM parity, and wb_ad_clusters_daily."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from app.tasks import bidder as bidder_tasks
from app.tasks import wb_collect
from app.utils import marketplace_credentials as mc
from app.utils.marketplace_actions import (
    STATUS_APPLIED,
    STATUS_BLOCKED,
    STATUS_SIMULATED,
    STATUS_UNSUPPORTED,
    PlannedAction,
    execute_action,
)

from collectors.marketplace_actions import (
    ActionResult,
    OzonAdsActionsClient,
    WbActionsClient,
    YmActionsClient,
)
from common.marketplace_credentials import Connection
from tests.fakes import FakeClickHouse


class _FakeLock:
    def ensure_held(self) -> None:
        pass


class _FakeLockScope:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> _FakeLock:
        return _FakeLock()

    def __exit__(self, *args: Any) -> None:
        pass


class _FakeRedis:
    def set(self, *a: Any, **k: Any) -> bool:
        return True

    def delete(self, *a: Any, **k: Any) -> None:
        return None


def _all_mp_connections() -> dict[str, Connection]:
    return {
        "wb": Connection("wb", "default", "org-a", "managed", {"WB_TOKEN_PROMOTION": "wb-tok"}),
        "ozon": Connection(
            "ozon",
            "default",
            "org-a",
            "managed",
            {"OZON_PERF_CLIENT_ID": "oz-cid", "OZON_PERF_CLIENT_SECRET": "oz-sec"},
        ),
        "ym": Connection(
            "ym",
            "default",
            "org-a",
            "managed",
            {"YM_API_KEY": "ym-key", "YM_BUSINESS_ID": "500", "YM_CAMPAIGN_ID": "default"},
        ),
    }


def test_bid_rule_defaults_dry_run_true() -> None:
    rule = bidder_tasks.BidRule.from_row(
        {
            "rule_id": "r1",
            "organization_id": "org-a",
            "campaign_id": "1001",
            "marketplace": "wb",
            "account_id": "default",
            "target_cpm": 250.0,
            "max_cpm": 400.0,
        }
    )
    assert rule.dry_run is True
    assert rule.strategy == "fixed_cpm"


def test_dry_run_simulation_on_wb_ozon_ym_writes_decisions_and_no_live_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_calls: list[str] = []

    class FakeWb:
        can_set_bids = True

        def __init__(self, **_: Any) -> None:
            pass

        def __enter__(self) -> FakeWb:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def set_bid(self, *a: Any, **k: Any) -> ActionResult:
            live_calls.append("wb.set_bid")
            return ActionResult(True, 200, "{}")

    class FakeOzon:
        configured = True

        def __init__(self, **_: Any) -> None:
            pass

        def __enter__(self) -> FakeOzon:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def set_product_bids(self, *a: Any, **k: Any) -> ActionResult:
            live_calls.append("ozon.set_product_bids")
            return ActionResult(True, 200, "{}")

    class FakeYm:
        configured = True

        def __init__(self, **_: Any) -> None:
            pass

        def __enter__(self) -> FakeYm:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def set_bids(self, *a: Any, **k: Any) -> ActionResult:
            live_calls.append("ym.set_bids")
            return ActionResult(True, 200, "{}")

    ch = FakeClickHouse()
    ch.on(
        "FROM dim_ad_rule",
        [
            {
                "rule_id": "r-wb",
                "organization_id": "org-a",
                "campaign_id": "1001",
                "marketplace": "wb",
                "account_id": "default",
                "target_cpm": 300.0,
                "max_cpm": 500.0,
                "product_id": "111222",
                "placement": "combined",
                "dry_run": 1,
                "strategy": "fixed_cpm",
            },
            {
                "rule_id": "r-ozon",
                "organization_id": "org-a",
                "campaign_id": "2002",
                "marketplace": "ozon",
                "account_id": "default",
                "target_cpm": 25.0,
                "max_cpm": 40.0,
                "product_id": "333444",
                "placement": "combined",
                "dry_run": 1,
                "strategy": "fixed_cpm",
                "bid_mode": "cpc",
            },
            {
                "rule_id": "r-ym",
                "organization_id": "org-a",
                "campaign_id": "3003",
                "marketplace": "ym",
                "account_id": "default",
                "target_cpm": 12.5,
                "max_cpm": 30.0,
                "product_id": "offer-1",
                "placement": "combined",
                "dry_run": 1,
                "strategy": "fixed_cpm",
                "bid_mode": "boost_pct",
            },
        ],
    )
    ch.on(
        "FROM dim_ad_campaign",
        [{"current_cpm": 200.0, "current_cpc": 15.0, "status": "active", "daily_budget": 5000.0}],
    )

    monkeypatch.setenv("MARKETPLACE_ACTIONS_ENABLED", "true")
    monkeypatch.setattr(mc, "snapshot", _all_mp_connections)
    monkeypatch.setattr(bidder_tasks, "get_ch_client", lambda: ch)
    monkeypatch.setattr(bidder_tasks, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(bidder_tasks, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(bidder_tasks, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "emit_event", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "WbActionsClient", FakeWb)
    monkeypatch.setattr(bidder_tasks, "OzonAdsActionsClient", FakeOzon)
    monkeypatch.setattr(bidder_tasks, "YmActionsClient", FakeYm)

    res = bidder_tasks.bidder_evaluate_rules()
    assert res["status"] == "success"
    assert res["checked"] == 3
    assert res[STATUS_SIMULATED] == 3
    assert live_calls == []

    decision_inserts = [rows for tbl, rows, _cols in ch.inserts if tbl == "fct_bidder_decisions"]
    all_decisions = [row for batch in decision_inserts for row in batch]
    assert len(all_decisions) == 3
    col_idx = {name: i for i, name in enumerate(bidder_tasks.DECISION_COLUMNS)}
    assert {row[col_idx["marketplace"]] for row in all_decisions} == {"wb", "ozon", "ym"}
    assert all(row[col_idx["dry_run"]] == 1 for row in all_decisions)
    assert all(row[col_idx["reason_human"]] for row in all_decisions)


def test_kill_switch_blocks_all_three_marketplaces(monkeypatch: pytest.MonkeyPatch) -> None:
    live_calls: list[str] = []

    class FakeClient:
        can_set_bids = True
        configured = True

        def __init__(self, **_: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def set_bid(self, *a: Any, **k: Any) -> ActionResult:
            live_calls.append("wb")
            return ActionResult(True, 200, "{}")

        def set_product_bids(self, *a: Any, **k: Any) -> ActionResult:
            live_calls.append("ozon")
            return ActionResult(True, 200, "{}")

        def set_bids(self, *a: Any, **k: Any) -> ActionResult:
            live_calls.append("ym")
            return ActionResult(True, 200, "{}")

    ch = FakeClickHouse()
    ch.on(
        "FROM dim_ad_rule",
        [
            {
                "rule_id": f"live-{mp}",
                "organization_id": "org-a",
                "campaign_id": "1001",
                "marketplace": mp,
                "account_id": "default",
                "target_cpm": 10.0 if mp == "ym" else 250.0,
                "max_cpm": 30.0 if mp == "ym" else 400.0,
                "product_id": "offer-1" if mp == "ym" else "111",
                "placement": "combined",
                "dry_run": 0,
            }
            for mp in ("wb", "ozon", "ym")
        ],
    )

    monkeypatch.delenv("MARKETPLACE_ACTIONS_ENABLED", raising=False)
    monkeypatch.setattr(mc, "snapshot", _all_mp_connections)
    monkeypatch.setattr(bidder_tasks, "get_ch_client", lambda: ch)
    monkeypatch.setattr(bidder_tasks, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(bidder_tasks, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(bidder_tasks, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "emit_event", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "WbActionsClient", FakeClient)
    monkeypatch.setattr(bidder_tasks, "OzonAdsActionsClient", FakeClient)
    monkeypatch.setattr(bidder_tasks, "YmActionsClient", FakeClient)

    res = bidder_tasks.bidder_evaluate_rules()
    assert res[STATUS_BLOCKED] == 3
    assert live_calls == []


def test_ab_hold_and_out_of_stock_guard_in_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    ch_ab = FakeClickHouse()
    ch_ab.on("FROM dim_product_notes", [{"count()": 1}])
    ch_ab.on(
        "FROM mrt_ad_cluster_stats",
        [
            {
                "cluster_id": "cl-1",
                "norm_query": "bad phrase",
                "impressions": 2000,
                "clicks": 20,
                "adds_to_cart": 0,
                "orders": 0,
                "cost_rub": 500.0,
                "revenue_rub": 0.0,
                "current_bid": 200.0,
                "status": "active",
            }
        ],
    )
    ch_ab.on(
        "FROM dim_ad_rule",
        [
            {
                "rule_id": "r-ab",
                "organization_id": "org-a",
                "campaign_id": "1001",
                "marketplace": "wb",
                "account_id": "default",
                "target_position": 2,
                "product_id": "777",
                "placement": "combined",
                "dry_run": 1,
                "strategy": "target_position",
                "auto_minus_config_json": json.dumps(
                    {"enabled": True, "max_spend_no_orders_rub": 200}
                ),
            }
        ],
    )

    monkeypatch.setattr(mc, "snapshot", _all_mp_connections)
    monkeypatch.setattr(bidder_tasks, "get_ch_client", lambda: ch_ab)
    monkeypatch.setattr(bidder_tasks, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(bidder_tasks, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(bidder_tasks, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "emit_event", lambda *a, **k: None)

    res_ab = bidder_tasks.bidder_evaluate_rules()
    assert res_ab["status"] == "success"
    # No minus_phrases action should be inserted when ab_hold is active
    assert not any(
        p["target_type"] == "minus_phrases"
        for _, p in ch_ab.commands_matching("INSERT INTO sys_marketplace_actions")
    )
    col_idx = {name: i for i, name in enumerate(bidder_tasks.DECISION_COLUMNS)}
    ab_decisions = [
        r for tbl, rows, _ in ch_ab.inserts if tbl == "fct_bidder_decisions" for r in rows
    ]
    assert ab_decisions[0][col_idx["reason_code"]] == "ab_hold_freeze"

    # Out-of-stock guard transitions to standby_bid
    ch_oos = FakeClickHouse()
    ch_oos.on("FROM mrt_stock_daily", [{"total_stock": 10}])
    ch_oos.on("FROM mrt_sales_daily", [{"sold_30d": 150}])  # 2 days < guard 5 days
    ch_oos.on(
        "FROM dim_ad_rule",
        [
            {
                "rule_id": "r-oos",
                "organization_id": "org-a",
                "campaign_id": "1001",
                "marketplace": "wb",
                "account_id": "default",
                "target_cpm": 300.0,
                "standby_bid": 80.0,
                "min_stock_days_guard": 5.0,
                "product_id": "777",
                "placement": "combined",
                "dry_run": 1,
                "strategy": "fixed_cpm",
            }
        ],
    )
    monkeypatch.setattr(bidder_tasks, "get_ch_client", lambda: ch_oos)
    res_oos = bidder_tasks.bidder_evaluate_rules()
    assert res_oos[STATUS_SIMULATED] == 1
    oos_decisions = [
        r for tbl, rows, _ in ch_oos.inserts if tbl == "fct_bidder_decisions" for r in rows
    ]
    assert oos_decisions[0][col_idx["action_type"]] == "standby"
    assert oos_decisions[0][col_idx["after_bid"]] == 80.0
    assert oos_decisions[0][col_idx["reason_code"]] == "out_of_stock_standby"


def test_non_colliding_idempotency_keys_and_ym_unsupported_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    rule_wb = bidder_tasks.BidRule(
        rule_id="r1",
        organization_id="org-a",
        campaign_id="1001",
        marketplace="wb",
        account_id="default",
        target_cpm=200.0,
        max_cpm=400.0,
        product_id="777",
        placement="combined",
        dry_run=False,
    )
    pause_action = PlannedAction(
        organization_id="org-a",
        source="bidder",
        rule_id="r1",
        marketplace="wb",
        account_id="default",
        target_type="campaign_status",
        target_id="1001",
        before_value=1.0,
        after_value=0.0,
        dry_run=False,
    )
    resume_action = PlannedAction(
        organization_id="org-a",
        source="bidder",
        rule_id="r1",
        marketplace="wb",
        account_id="default",
        target_type="campaign_status",
        target_id="1001",
        before_value=0.0,
        after_value=1.0,
        dry_run=False,
    )
    m1, _ = bidder_tasks.build_minus_phrases_action(rule_wb, ["фраза один", "фраза два"]) or (
        None,
        [],
    )
    m2, _ = bidder_tasks.build_minus_phrases_action(rule_wb, ["фраза три", "фраза четыре"]) or (
        None,
        [],
    )
    assert m1 is not None and m2 is not None
    keys = {
        pause_action.idempotency_key(now),
        resume_action.idempotency_key(now),
        m1.idempotency_key(now),
        m2.idempotency_key(now),
    }
    assert len(keys) == 4

    # YM pause/minus_phrases -> STATUS_UNSUPPORTED
    monkeypatch.setenv("MARKETPLACE_ACTIONS_ENABLED", "true")
    ch = FakeClickHouse()
    ym_rule = bidder_tasks.BidRule(
        rule_id="r-ym",
        organization_id="org-a",
        campaign_id="2001",
        marketplace="ym",
        account_id="default",
        target_cpm=5.0,
        max_cpm=15.0,
        product_id="offer-1",
        placement="combined",
        dry_run=False,
    )
    ym_pause = PlannedAction(
        organization_id="org-a",
        source="bidder",
        rule_id="r-ym",
        marketplace="ym",
        account_id="default",
        target_type="campaign_status",
        target_id="2001",
        before_value=1.0,
        after_value=0.0,
        dry_run=False,
    )
    exec_fn = bidder_tasks.action_executor(
        WbActionsClient(),
        YmActionsClient(),
        OzonAdsActionsClient(),
        ym_rule,
        ym_pause,
    )
    assert exec_fn is None
    assert execute_action(ch, ym_pause, exec_fn) == STATUS_UNSUPPORTED


def test_ozon_live_execution_and_wb_ad_clusters_daily_populates_mart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ozon_calls: list[tuple[str, Any]] = []

    class FakeOzon:
        configured = True

        def set_product_bids(self, cid: str, bids: Any, **kw: Any) -> ActionResult:
            ozon_calls.append(("set_product_bids", (cid, bids, kw)))
            return ActionResult(True, 200, "{}")

        def deactivate_campaign(self, cid: str) -> ActionResult:
            ozon_calls.append(("deactivate_campaign", cid))
            return ActionResult(True, 200, "{}")

    rule_oz = bidder_tasks.BidRule(
        rule_id="r-oz",
        organization_id="org-a",
        campaign_id="camp-oz",
        marketplace="ozon",
        account_id="default",
        target_cpm=22.0,
        max_cpm=40.0,
        product_id="999001",
        placement="combined",
        dry_run=False,
        bid_mode="cpc",
    )
    bid_act = PlannedAction(
        organization_id="org-a",
        source="bidder",
        rule_id="r-oz",
        marketplace="ozon",
        account_id="default",
        target_type="bid_cpc",
        target_id="camp-oz:999001:combined",
        before_value=15.0,
        after_value=22.0,
        dry_run=False,
    )
    monkeypatch.setenv("MARKETPLACE_ACTIONS_ENABLED", "true")
    ch_oz = FakeClickHouse()
    st = execute_action(
        ch_oz,
        bid_act,
        bidder_tasks.action_executor(
            WbActionsClient(),
            YmActionsClient(),
            FakeOzon(),  # type: ignore[arg-type]
            rule_oz,
            bid_act,
        ),
    )
    assert st == STATUS_APPLIED
    assert ozon_calls[0][0] == "set_product_bids"

    # wb_ad_clusters_daily populates both raw_wb_ad_clusters_daily and mrt_ad_cluster_stats
    inserted: list[tuple[str, list[dict[str, Any]]]] = []

    class FakeWbClient:
        def promotion_campaigns(self) -> list[dict[str, Any]]:
            return [{"advertId": 5001, "autoParams": {"nms": [111222]}}]

        def promotion_cluster_stats(self, items: Any, d1: Any, d2: Any) -> list[dict[str, Any]]:
            assert (5001, 111222) in items
            return [
                {
                    "advert_id": 5001,
                    "nm_id": 111222,
                    "day": "2026-12-19",
                    "cluster_id": "cl-full",
                    "norm_query": "термос мужской",
                    "impressions": 1000,
                    "clicks": 100,
                    "adds_to_cart": 15,
                    "orders": 5,
                    "cost": 500.0,
                    "revenue": 5000.0,
                    "avg_pos": 3.5,
                    "current_bid": 280.0,
                },
                {
                    "advert_id": 5001,
                    "nm_id": 111222,
                    "day": "2026-12-19",
                    "cluster_id": "cl-gap",
                    "norm_query": "кружка редкая",
                    "impressions": 50,
                    "clicks": 1,
                    "adds_to_cart": 0,
                    "orders": 0,
                    "cost": 10.0,
                    "revenue": 0.0,
                },
            ]

        def close(self) -> None:
            pass

    monkeypatch.setattr(mc, "snapshot", _all_mp_connections)
    monkeypatch.setattr(wb_collect, "_wb_client", lambda _cap: FakeWbClient())
    monkeypatch.setattr(wb_collect, "get_ch_client", lambda: FakeClickHouse())
    monkeypatch.setattr(wb_collect, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(wb_collect, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(wb_collect, "ensure_marketplace_account_registered", lambda *a, **k: False)
    monkeypatch.setattr(wb_collect, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(
        wb_collect,
        "get_dataset_sync_settings",
        lambda *a, **k: {"enabled": True, "overlap_days": 7},
    )

    def _record_insert(_ch: Any, table: str, _cols: Any, rows: list[dict[str, Any]]) -> int:
        inserted.append((table, list(rows)))
        return len(rows)

    monkeypatch.setattr(
        wb_collect,
        "insert_rows",
        _record_insert,
    )

    res_clusters = wb_collect.wb_ad_clusters_daily()
    assert res_clusters["status"] == "success"
    assert res_clusters["rows"] == 2
    assert res_clusters["mart_rows"] == 2
    raw_tbl, raw_rows = inserted[0]
    mart_tbl, mart_rows = inserted[1]
    assert raw_tbl == "raw_wb_ad_clusters_daily" and len(raw_rows) == 2
    assert mart_tbl == "mrt_ad_cluster_stats" and len(mart_rows) == 2
    by_id = {r["cluster_id"]: r for r in mart_rows}
    assert by_id["cl-full"]["maturity_tier"] == "FULL"
    assert by_id["cl-full"]["cpo_rub"] == 100.0
    assert by_id["cl-full"]["drr_pct"] == 10.0
    assert by_id["cl-gap"]["maturity_tier"] == "GAP"
    assert by_id["cl-gap"]["cpo_rub"] is None


def test_worker_processes_pending_exclude_with_full_list_merge_even_when_autominus_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_phrases: list[tuple[int, list[str]]] = []

    class FakeWb:
        can_set_bids = True

        def __init__(self, **_: Any) -> None:
            pass

        def __enter__(self) -> FakeWb:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def set_bid(self, *a: Any, **k: Any) -> ActionResult:
            return ActionResult(True, 200, "{}")

        def set_minus_phrases(self, advert_id: int, phrases: list[str], **_: Any) -> ActionResult:
            sent_phrases.append((advert_id, list(phrases)))
            return ActionResult(True, 200, "{}")

    ch = FakeClickHouse()
    ch.on(
        "FROM dim_ad_rule",
        [
            {
                "rule_id": "r-wb-manual",
                "organization_id": "org-a",
                "campaign_id": "1001",
                "marketplace": "wb",
                "account_id": "default",
                "target_cpm": 200.0,
                "max_cpm": 400.0,
                "product_id": "777",
                "placement": "combined",
                "dry_run": 0,
                "strategy": "fixed_cpm",
                "auto_minus_config_json": json.dumps({"enabled": False}),
            }
        ],
    )
    ch.on(
        "FROM dim_ad_campaign",
        [{"current_cpm": 200.0, "current_cpc": None, "status": "active", "daily_budget": None}],
    )
    ch.on(
        "FROM mrt_ad_cluster_stats",
        [
            {
                "cluster_id": "cl-existing",
                "norm_query": "уже исключенная",
                "impressions": 1000,
                "clicks": 10,
                "adds_to_cart": 0,
                "orders": 0,
                "cost_rub": 200.0,
                "revenue_rub": 0.0,
                "current_bid": 200.0,
                "status": "excluded",
            },
            {
                "cluster_id": "cl-queued",
                "norm_query": "новая из очереди",
                "impressions": 200,
                "clicks": 5,
                "adds_to_cart": 0,
                "orders": 0,
                "cost_rub": 50.0,
                "revenue_rub": 0.0,
                "current_bid": 200.0,
                "status": "pending_exclude",
            },
        ],
    )

    monkeypatch.setenv("MARKETPLACE_ACTIONS_ENABLED", "true")
    monkeypatch.setattr(mc, "snapshot", _all_mp_connections)
    monkeypatch.setattr(bidder_tasks, "get_ch_client", lambda: ch)
    monkeypatch.setattr(bidder_tasks, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(bidder_tasks, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(bidder_tasks, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "emit_event", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "WbActionsClient", FakeWb)

    res = bidder_tasks.bidder_evaluate_rules()
    assert res[STATUS_APPLIED] == 1
    assert sent_phrases == [(1001, ["новая из очереди", "уже исключенная"])]
    assert ch.commands_matching("ALTER TABLE mrt_ad_cluster_stats UPDATE status = 'excluded'")
