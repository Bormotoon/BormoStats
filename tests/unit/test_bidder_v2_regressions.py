"""Gate 2 regression tests for Bidder v2 API/Service edge cases."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.models.bidder import ClusterExcludeRequest
from app.services.bidder_service import BidderService

from tests.fakes import FakeClickHouse


def _rule_row(
    *,
    rule_id: str,
    marketplace: str,
    campaign_id: str,
    product_id: str,
    strategy: str = "target_drr",
    bid_mode: str = "",
) -> dict[str, Any]:
    ts = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    return {
        "rule_id": rule_id,
        "campaign_id": campaign_id,
        "marketplace": marketplace,
        "account_id": "default",
        "target_cpm": 0.5 if marketplace == "ym" else 0.0,
        "max_cpm": 25.0 if marketplace == "ym" else 500.0,
        "target_position": 0,
        "product_id": product_id,
        "placement": "combined",
        "is_active": 1,
        "dry_run": 1,
        "strategy": strategy,
        "bid_mode": bid_mode,
        "min_bid": 1.0 if marketplace == "ym" else 5.0,
        "max_bid": 25.0 if marketplace == "ym" else 500.0,
        "standby_bid": 0.0,
        "step_bid": 0.0,
        "max_step_pct": 20.0,
        "target_drr_pct": 12.0,
        "max_drr_pct": 20.0,
        "target_cpo_rub": 0.0,
        "max_cpo_rub": 0.0,
        "target_pos_min": 0,
        "target_pos_max": 0,
        "competitor_product_id": "",
        "organic_top_guard_pos": 0,
        "min_stock_days_guard": 0.0,
        "use_rnp_plan_pacing": 0,
        "schedule_json": "",
        "ab_hold_note_id": "",
        "auto_minus_config_json": "{}",
        "auto_paused": 0,
        "auto_pause_reason": "",
        "auto_paused_at": None,
        "created_at": ts,
        "updated_at": ts,
    }


def test_simulate_rule_reads_raw_marketplace_funnel_tables_like_worker() -> None:
    """BidderService.simulate_rule must match worker funnel sources (raw WB/Ozon/YM tables)."""
    fixtures = [
        (
            "wb",
            "cpm",
            "777",
            "FROM raw_wb_ads_daily",
            {"imp": 5000, "clk": 200, "ord": 10, "cost": 1500.0, "rev": 20000.0},
        ),
        (
            "ozon",
            "cpc",
            "333444",
            "FROM raw_ozon_sku_ad_reports",
            {"imp": 3000, "clk": 150, "ord": 8, "cost": 1200.0, "rev": 16000.0},
        ),
        (
            "ym",
            "boost_pct",
            "SKU-YM-101",
            "FROM raw_ym_ads_offers",
            {"imp": 2000, "clk": 100, "carts": 15, "ord": 5, "cost": 600.0, "rev": 10000.0},
        ),
    ]
    for mp, bid_mode, pid, raw_sql, raw_row in fixtures:
        ch = FakeClickHouse().on("SELECT count() FROM dim_account", [{"count()": 1}])
        ch.on(
            "FROM dim_ad_rule",
            [
                _rule_row(
                    rule_id=f"r-{mp}",
                    marketplace=mp,
                    campaign_id="1001",
                    product_id=pid,
                    bid_mode=bid_mode,
                )
            ],
        )
        ch.on(
            "FROM dim_ad_campaign",
            [
                {
                    "current_cpm": 200.0 if mp == "wb" else 10.0,
                    "current_cpc": 15.0,
                    "status": "active",
                    "daily_budget": 5000.0,
                }
            ],
        )
        ch.on(raw_sql, [raw_row])

        sim = BidderService(ch, "org-a").simulate_rule(f"r-{mp}")
        assert sim is not None
        assert sim.maturity_tier == "FULL", f"{mp}: expected FULL, got {sim.maturity_tier}"
        assert sim.window_days_used == 7, f"{mp}: expected window 7, got {sim.window_days_used}"
        assert sim.resolve_cpo_rub == 240.0, (
            f"{mp}: expected resolve_cpo=240.0, got {sim.resolve_cpo_rub}"
        )


def test_exclude_cluster_queued_does_not_mark_excluded_without_worker_queue() -> None:
    """Queued manual exclusion (immediate=False) must leave a pending signal for the worker."""
    ts = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    ch = FakeClickHouse().on("SELECT count() FROM dim_account", [{"count()": 1}])
    ch.on(
        "FROM dim_ad_rule",
        [
            _rule_row(
                rule_id="r-wb",
                marketplace="wb",
                campaign_id="1001",
                product_id="777",
                strategy="fixed_cpm",
            )
        ],
    )
    ch.on(
        "FROM mrt_ad_cluster_stats",
        [
            {
                "day": "2026-12-19",
                "marketplace": "wb",
                "account_id": "default",
                "campaign_id": "1001",
                "product_id": "777",
                "cluster_id": "cl-manual",
                "norm_query": "ручной минус",
                "impressions": 100,
                "clicks": 5,
                "adds_to_cart": 0,
                "orders": 0,
                "cost_rub": 50.0,
                "revenue_rub": 0.0,
                "ctr_pct": 5.0,
                "cr_pct": 0.0,
                "cpo_rub": None,
                "drr_pct": None,
                "avg_pos": 5.0,
                "current_bid": 200.0,
                "status": "active",
                "maturity_tier": "GAP",
                "updated_at": ts,
            }
        ],
    )

    resp = BidderService(ch, "org-a").exclude_cluster(
        "cl-manual",
        ClusterExcludeRequest(
            marketplace="wb",
            account_id="default",
            campaign_id="1001",
            norm_query="ручной минус",
            action="exclude",
            rule_id="r-wb",
            immediate=False,
        ),
    )
    assert resp.status == "queued"

    cluster_inserts = [rows for tbl, rows, _ in ch.inserts if tbl == "mrt_ad_cluster_stats"]
    written_status = cluster_inserts[-1][0][19] if cluster_inserts else None
    rule_cmds = ch.commands_matching("INSERT INTO dim_ad_rule")
    rule_auto_minus = rule_cmds[-1][1]["auto_minus_config_json"] if rule_cmds else "{}"
    action_cmds = ch.commands_matching("INSERT INTO sys_marketplace_actions")

    # Worker skips status == 'excluded'; either cluster must use a pending status (e.g.
    # 'pending_exclude'), rule auto_minus_config must hold pending phrases, or an action
    # must have been recorded in sys_marketplace_actions.
    assert written_status != "excluded" or "ручной минус" in rule_auto_minus or bool(action_cmds)
