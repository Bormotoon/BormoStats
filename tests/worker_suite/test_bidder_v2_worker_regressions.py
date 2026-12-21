"""Gate 2 worker regression tests for YM offer_id -> product_id resolution."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.tasks import bidder as bidder_tasks

from collectors.marketplace_actions import OzonAdsActionsClient, WbActionsClient, YmActionsClient
from tests.fakes import FakeClickHouse


def test_ym_turnover_and_rnp_pacing_resolve_offer_id_via_dim_product() -> None:
    """YM rules store offer_id in product_id; stock/sales marts are keyed by market_sku."""
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    ch = FakeClickHouse()
    ch.on("FROM dim_product", [{"product_id": "99887766"}])
    ch.on(
        "FROM mrt_stock_daily",
        [{"total_stock": 10}],
    )
    ch.on(
        "FROM mrt_sales_daily",
        [{"sold_30d": 150, "rev_mtd": 12000.0}],
    )
    ch.on("FROM dim_sales_plan", [{"plan_revenue_rub": 60000.0}])

    ym_rule = bidder_tasks.BidRule(
        rule_id="r-ym-oos",
        organization_id="org-a",
        campaign_id="3003",
        marketplace="ym",
        account_id="default",
        target_cpm=10.0,
        max_cpm=30.0,
        product_id="SKU-YM-101",
        placement="combined",
        dry_run=True,
        strategy="target_drr",
        bid_mode="boost_pct",
        standby_bid=0.8,
        min_stock_days_guard=7.0,
        target_drr_pct=10.0,
        max_drr_pct=20.0,
        use_rnp_plan_pacing=True,
    )

    # Ensure turnover_days is resolved even though mrt_stock_daily/mrt_sales_daily
    # are keyed by market_sku ("99887766") rather than offer_id ("SKU-YM-101").
    def _stock_and_sales_aware_query(sql: str, parameters: dict[str, Any] | None = None) -> Any:
        params = parameters or {}
        if ("FROM mrt_stock_daily" in sql or "FROM mrt_sales_daily" in sql) and (
            params.get("pid") != "99887766"
        ):
            from tests.fakes import _Result

            return _Result([])
        return orig_query(sql, parameters)

    orig_query = ch.query
    ch.query = _stock_and_sales_aware_query  # type: ignore[method-assign]

    dec, _, _ = bidder_tasks._evaluate_single_rule(
        ch,
        run_id="run-ym-1",
        rule=ym_rule,
        wb=WbActionsClient(),
        ym=YmActionsClient(),
        ozon=OzonAdsActionsClient(),
        now=now,
    )
    assert dec.action_type == "standby"
    assert dec.reason_code == "out_of_stock_standby"
    assert dec.after_bid == 0.8
