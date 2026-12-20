"""Unit tests for common/bidder_clusters.py (Pure Math Engine)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from common.bidder_clusters import (
    AutoMinusConfig,
    ClusterStats,
    check_campaign_auto_pause,
    classify_maturity_tier,
    evaluate_cluster_exclusions,
    parse_auto_minus_config,
    rebalance_clusters,
)

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def _cluster(
    cid: str,
    query: str,
    *,
    impressions: int = 1000,
    clicks: int = 30,
    adds_to_cart: int = 3,
    orders: int = 3,
    cost_rub: float = 300.0,
    current_bid: float | None = 200.0,
    status: str = "active",
    last_raised_at: datetime | None = None,
    last_above_target_at: datetime | None = None,
) -> ClusterStats:
    return ClusterStats(
        cluster_id=cid,
        norm_query=query,
        impressions=impressions,
        clicks=clicks,
        adds_to_cart=adds_to_cart,
        orders=orders,
        cost_rub=cost_rub,
        current_bid=current_bid,
        status=status,
        last_raised_at=last_raised_at,
        last_above_target_at=last_above_target_at,
    )


def test_parse_auto_minus_config_and_defaults() -> None:
    assert parse_auto_minus_config(None) == AutoMinusConfig()
    assert parse_auto_minus_config("not-json") == AutoMinusConfig()
    cfg = parse_auto_minus_config(
        {
            "enabled": True,
            "min_views": 700,
            "whitelist_phrases": ["  Бренд ", ""],
            "max_gap_enable_per_tick": 2,
        }
    )
    assert cfg.enabled is True
    assert cfg.min_views == 700
    assert cfg.whitelist_phrases == ("Бренд",)
    assert cfg.max_gap_enable_per_tick == 2


def test_classify_maturity_tier_full_pfo_gap() -> None:
    assert classify_maturity_tier(1000, 30, 5, 3) == "FULL"
    assert classify_maturity_tier(500, 20, 0, 1) == "PFO"  # 1 order
    assert classify_maturity_tier(500, 15, 0, 0) == "PFO"  # >= 15 clicks
    assert classify_maturity_tier(200, 3, 1, 0) == "PFO"  # >= 1 cart
    assert classify_maturity_tier(100, 0, 0, 0) == "GAP"  # 0 clicks, 0 orders
    assert classify_maturity_tier(-10, -5, -1, -1) == "GAP"


def test_evaluate_cluster_exclusions_rules_whitelist_and_ab_hold() -> None:
    cfg = AutoMinusConfig(
        enabled=True,
        min_views=500,
        min_clicks=15,
        max_spend_no_orders_rub=300.0,
        max_cpo_multiplier=2.0,
        min_ctr_pct=0.3,
        whitelist_phrases=("Ключевой Запрос",),
    )
    clusters = [
        _cluster(
            "c1",
            "дорогая без заказов",
            impressions=800,
            clicks=20,
            adds_to_cart=0,
            orders=0,
            cost_rub=450.0,
        ),
        _cluster(
            "c2",
            "дорогой cpo",
            impressions=1000,
            clicks=25,
            adds_to_cart=3,
            orders=2,
            cost_rub=1000.0,
        ),
        _cluster(
            "c3",
            "низкий ctr",
            impressions=2000,
            clicks=2,
            adds_to_cart=0,
            orders=0,
            cost_rub=50.0,
        ),
        _cluster(
            "c4",
            "ключевой запрос",
            impressions=2000,
            clicks=20,
            adds_to_cart=0,
            orders=0,
            cost_rub=600.0,
        ),
        _cluster(
            "c5",
            "эффективный",
            impressions=1000,
            clicks=40,
            adds_to_cart=8,
            orders=5,
            cost_rub=500.0,
        ),
    ]

    decisions = evaluate_cluster_exclusions(
        clusters, target_cpo_rub=200.0, config=cfg, ab_hold_active=False
    )
    by_id = {d.cluster_id: d for d in decisions}

    assert by_id["c1"].action == "exclude_phrase"
    assert by_id["c1"].reason_code == "no_orders_spend_limit"

    assert by_id["c2"].action == "exclude_phrase"
    assert by_id["c2"].reason_code == "cpo_exceeds_limit"

    assert by_id["c3"].action == "exclude_phrase"
    assert by_id["c3"].reason_code == "low_ctr_no_orders"

    # Case-insensitive whitelist protection
    assert by_id["c4"].action == "whitelisted"
    assert by_id["c4"].reason_code == "whitelisted"

    # Healthy cluster not excluded
    assert "c5" not in by_id

    # When ab_hold_active=True, zero exclusions emitted (ab_hold_freeze), whitelist still protected
    frozen = evaluate_cluster_exclusions(
        clusters, target_cpo_rub=200.0, config=cfg, ab_hold_active=True
    )
    assert not any(d.action == "exclude_phrase" for d in frozen)
    frozen_by_id = {d.cluster_id: d for d in frozen}
    assert frozen_by_id["c1"].action == "ab_hold_freeze"
    assert frozen_by_id["c1"].reason_code == "ab_hold_freeze"
    assert frozen_by_id["c4"].action == "whitelisted"

    # Disabled config emits nothing
    disabled_res = evaluate_cluster_exclusions(
        clusters, target_cpo_rub=200.0, config=AutoMinusConfig(enabled=False)
    )
    assert disabled_res == []


def test_rebalance_clusters_down_up_gap_limit_and_cooldown() -> None:
    cfg = AutoMinusConfig(
        enabled=True,
        above_target_cooldown_minutes=60,
        max_gap_enable_per_tick=1,
    )
    clusters = [
        _cluster(
            "down",
            "дорогой",
            impressions=1000,
            clicks=30,
            orders=2,
            cost_rub=800.0,
            current_bid=200.0,
        ),
        _cluster(
            "up_ok",
            "дешевый готов",
            impressions=1000,
            clicks=30,
            orders=4,
            cost_rub=400.0,
            current_bid=200.0,
            last_above_target_at=NOW - timedelta(minutes=90),
        ),
        _cluster(
            "up_cooldown",
            "дешевый на паузе",
            impressions=1000,
            clicks=30,
            orders=4,
            cost_rub=400.0,
            current_bid=200.0,
            last_above_target_at=NOW - timedelta(minutes=20),
        ),
        _cluster(
            "gap1",
            "новый 1",
            impressions=10,
            clicks=0,
            adds_to_cart=0,
            orders=0,
            cost_rub=0.0,
            current_bid=0.0,
            status="paused",
        ),
        _cluster(
            "gap2",
            "новый 2",
            impressions=10,
            clicks=0,
            adds_to_cart=0,
            orders=0,
            cost_rub=0.0,
            current_bid=0.0,
            status="paused",
        ),
    ]

    res = rebalance_clusters(
        clusters,
        target_cpo_rub=200.0,
        min_bid=100.0,
        max_bid=500.0,
        step_pct=20.0,
        config=cfg,
        now=NOW,
    )
    by_id = {r.cluster_id: r for r in res}

    assert by_id["down"].direction == "DOWN"
    assert by_id["down"].after_bid == 160.0

    assert by_id["up_ok"].direction == "UP"
    assert by_id["up_ok"].after_bid == 240.0

    assert by_id["up_cooldown"].direction == "HOLD"
    assert by_id["up_cooldown"].reason_code == "above_target_min_bid_cooldown"
    assert by_id["up_cooldown"].after_bid == 200.0

    assert by_id["gap1"].direction == "ENABLE_GAP"
    assert by_id["gap1"].maturity_tier == "GAP"
    assert by_id["gap1"].after_bid == 100.0

    assert by_id["gap2"].direction == "HOLD"
    assert by_id["gap2"].reason_code == "max_gap_enable_per_tick_reached"


def test_check_campaign_auto_pause() -> None:
    cfg = AutoMinusConfig(
        enabled=True, pause_on_empty_keywords=True, auto_shelf_exhausted_pause=True
    )
    empty_dec = check_campaign_auto_pause(
        active_clusters_count=0,
        total_clusters_count=5,
        config=cfg,
        marketplace="wb",
    )
    assert empty_dec is not None
    assert empty_dec.should_pause is True
    assert empty_dec.reason_code == "pause_on_empty_keywords"

    shelf_dec = check_campaign_auto_pause(
        active_clusters_count=3,
        total_clusters_count=5,
        config=cfg,
        shelf_budget_exhausted=True,
        marketplace="ozon",
    )
    assert shelf_dec is not None
    assert shelf_dec.reason_code == "auto_shelf_exhausted_pause"

    assert (
        check_campaign_auto_pause(
            active_clusters_count=3, total_clusters_count=5, config=cfg, marketplace="wb"
        )
        is None
    )
    assert (
        check_campaign_auto_pause(
            active_clusters_count=0, total_clusters_count=0, config=cfg, marketplace="ym"
        )
        is None
    )
