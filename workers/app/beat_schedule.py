"""Periodic Celery Beat schedule."""

from __future__ import annotations

import os as _os

from celery.schedules import crontab

beat_schedule = {
    "ym_quota_recovery": {"task": "tasks.ym_collect.ym_recover", "schedule": 30.0},
    "ym_tariff_quotes_snapshot": {
        "task": "tasks.ym_collect.ym_tariff_quotes_snapshot",
        "schedule": crontab(minute="16", hour="*/6"),
    },
    "ym_order_stats_recent": {
        "task": "tasks.ym_collect.ym_order_stats_recent",
        "schedule": crontab(minute="8,38"),
    },
    "ym_campaigns_snapshot": {
        "task": "tasks.ym_collect.ym_campaigns_snapshot",
        "schedule": crontab(minute="32", hour="*/2"),
    },
    "ym_bids_snapshot": {
        "task": "tasks.ym_collect.ym_bids_snapshot",
        "schedule": crontab(minute="*/15"),
    },
    "ym_offer_mappings_snapshot": {
        "task": "tasks.ym_collect.ym_offer_mappings_snapshot",
        "schedule": crontab(minute="37", hour="*/2"),
    },
    "ym_public_snapshot": {
        "task": "tasks.competitor_collect.ym_public_snapshot",
        "schedule": crontab(minute="35", hour="*/2"),
    },
    "wb_sales_incremental": {
        "task": "tasks.wb_collect.wb_sales_incremental",
        "schedule": crontab(minute="*/15"),
    },
    "wb_orders_incremental": {
        "task": "tasks.wb_collect.wb_orders_incremental",
        "schedule": crontab(minute="*/15"),
    },
    "wb_stocks_snapshot": {
        "task": "tasks.wb_collect.wb_stocks_snapshot",
        "schedule": crontab(minute="*/30"),
    },
    "wb_funnel_roll": {
        "task": "tasks.wb_collect.wb_funnel_roll",
        "schedule": crontab(minute="5", hour="*/1"),
    },
    "wb_campaigns_snapshot": {
        "task": "tasks.wb_collect.wb_campaigns_snapshot",
        "schedule": crontab(minute="22", hour="*/2"),
    },
    "wb_ads_daily": {
        "task": "tasks.wb_collect.wb_ads_daily",
        "schedule": crontab(minute="42", hour="*/3"),
    },
    "wb_ad_clusters_daily": {
        "task": "tasks.wb_collect.wb_ad_clusters_daily",
        "schedule": crontab(minute="52", hour="*/3"),
    },
    "wb_sales_backfill_14d": {
        "task": "tasks.wb_collect.wb_sales_backfill_days",
        "schedule": crontab(minute="10", hour="3"),
    },
    "wb_orders_backfill_14d": {
        "task": "tasks.wb_collect.wb_orders_backfill_days",
        "schedule": crontab(minute="20", hour="3"),
    },
    "wb_funnel_backfill_14d": {
        "task": "tasks.wb_collect.wb_funnel_backfill_days",
        "schedule": crontab(minute="30", hour="3"),
    },
    "ozon_postings_incremental": {
        "task": "tasks.ozon_collect.ozon_postings_incremental",
        "schedule": crontab(minute="*/20"),
    },
    "ym_orders_recent": {
        "task": "tasks.ym_collect.ym_orders_recent",
        "schedule": crontab(minute="*/20"),
    },
    "ym_stocks_snapshot": {
        "task": "tasks.ym_collect.ym_stocks_snapshot",
        "schedule": crontab(minute="*/30"),
    },
    "ym_prices_snapshot": {
        "task": "tasks.ym_collect.ym_prices_snapshot",
        "schedule": crontab(minute="*/30"),
    },
    "ym_funnel_recent": {
        "task": "tasks.ym_collect.ym_funnel_recent",
        "schedule": crontab(minute="15", hour="*/2"),
    },
    "ym_ads_recent": {
        "task": "tasks.ym_collect.ym_ads_recent",
        "schedule": crontab(minute="35", hour="*/3"),
    },
    "ym_finance_recent": {
        "task": "tasks.ym_collect.ym_finance_recent",
        "schedule": crontab(minute="45"),
    },
    "ozon_stocks_snapshot": {
        "task": "tasks.ozon_collect.ozon_stocks_snapshot",
        "schedule": crontab(minute="*/30"),
    },
    "ozon_finance_incremental": {
        "task": "tasks.ozon_collect.ozon_finance_incremental",
        # Ozon sales come from the realization accruals: hourly keeps them as fresh as WB
        # (a run reads the last 3 days, one request per day)
        "schedule": crontab(minute="50"),
    },
    # finance block: the seller cabinet's balance, payouts and every charge
    "ozon_finance_balance": {
        "task": "tasks.ozon_collect.ozon_finance_balance",
        "schedule": crontab(minute="52"),
    },
    "wb_finance_report": {
        "task": "tasks.wb_collect.wb_finance_report",
        "schedule": crontab(minute="17"),
    },
    # API-02: nightly deep finance resync (45 days) for all 3 marketplaces (wb, ozon, ym)
    "wb_finance_deep_resync": {
        "task": "tasks.wb_collect.wb_finance_report_backfill_days",
        "schedule": crontab(minute="15", hour="3"),
        "kwargs": {"days": 45},
    },
    "ozon_finance_deep_resync": {
        "task": "tasks.ozon_collect.ozon_finance_backfill_days",
        "schedule": crontab(minute="35", hour="3"),
        "kwargs": {"days": 45},
    },
    "ozon_finance_balance_deep_resync": {
        "task": "tasks.ozon_collect.ozon_finance_balance_backfill_days",
        "schedule": crontab(minute="45", hour="3"),
        "kwargs": {"days": 45},
    },
    "ym_finance_deep_resync": {
        "task": "tasks.ym_collect.ym_finance_backfill_days",
        "schedule": crontab(minute="55", hour="3"),
        "kwargs": {"days": 45},
    },
    "wb_balance_snapshot": {
        "task": "tasks.wb_collect.wb_balance_snapshot",
        "schedule": crontab(minute="19"),
    },
    "ozon_ads_daily": {
        "task": "tasks.ozon_collect.ozon_ads_daily",
        "schedule": crontab(minute="40", hour="*/6"),
    },
    "ozon_campaigns_snapshot": {
        "task": "tasks.ozon_collect.ozon_campaigns_snapshot",
        "schedule": crontab(minute="25", hour="*/6"),
    },
    "ozon_sku_ad_reports_daily": {
        "task": "tasks.ozon_collect.ozon_sku_ad_reports_daily",
        "schedule": crontab(minute="45", hour="*/6"),
    },
    "ozon_cpo_orders_daily": {
        "task": "tasks.ozon_collect.ozon_cpo_orders_daily",
        "schedule": crontab(minute="10", hour="3,15"),
    },
    "ozon_cis_buyouts_daily": {
        "task": "tasks.ozon_collect.ozon_cis_buyouts_daily",
        "schedule": crontab(minute="15", hour="4"),
    },
    "ozon_realization_monthly": {
        "task": "tasks.ozon_collect.ozon_realization_monthly",
        "schedule": crontab(minute="30", hour="5"),
    },
    "transform_raw_to_stg": {
        "task": "tasks.transforms.transform_all_recent",
        "schedule": crontab(minute="5,35"),
    },
    "build_marts_recent": {
        "task": "tasks.marts.build_marts_recent",
        "schedule": crontab(minute="20,50"),
    },
    "build_marts_backfill_14d": {
        "task": "tasks.marts.build_marts_backfill_days",
        "schedule": crontab(minute="20", hour="4"),
    },
    "automation_rules_run": {
        "task": "tasks.maintenance.run_automation_rules",
        "schedule": crontab(minute="0", hour="9,15,21"),
    },
    "maintenance_prune_raw": {
        "task": "tasks.maintenance.prune_old_raw",
        "schedule": crontab(minute="0", hour="2"),
    },
    "maintenance_data_quality": {
        "task": "tasks.maintenance.run_data_quality_checks",
        "schedule": crontab(minute="58", hour="*"),
    },
    "competitor_wb_product_cards": {
        "task": "tasks.competitor_collect.wb_product_cards",
        "schedule": crontab(minute="15", hour="*/1"),
    },
    "competitor_wb_search_results": {
        "task": "tasks.competitor_collect.wb_search_results",
        "schedule": crontab(minute="30", hour="*/2"),
    },
    "competitor_ozon_product_cards": {
        "task": "tasks.competitor_collect.ozon_product_cards",
        "schedule": crontab(minute="25", hour="*/1"),
    },
    "competitor_build_marts": {
        "task": "tasks.competitor_collect.build_marts",
        "schedule": crontab(minute="45", hour="*/1"),
    },
    "bidder_evaluate_rules": {
        "task": "tasks.bidder.bidder_evaluate_rules",
        "schedule": crontab(minute="*/5"),
    },
    "repricer_evaluate_rules": {
        "task": "tasks.repricer.repricer_evaluate_rules",
        "schedule": crontab(minute="*/10"),
    },
    # reviews and the auto replies to reviews without text
    "reviews_sync": {
        "task": "tasks.reviews.sync_reviews",
        "schedule": crontab(minute="7,22,37,52"),
    },
    "insights_generate_tasks": {
        "task": "tasks.insights.generate_actionable_tasks",
        "schedule": crontab(minute="0", hour="6"),
    },
    "insights_daily_digest": {
        "task": "tasks.insights.send_daily_digest",
        "schedule": crontab(minute="30", hour="7"),
    },
    "history_wb_catalog": {
        "task": "tasks.history.wb_catalog_snapshot",
        "schedule": crontab(minute="12", hour="*/1"),
    },
    "history_ozon_catalog": {
        "task": "tasks.history.ozon_catalog_snapshot",
        "schedule": crontab(minute="27", hour="*/1"),
    },
    "history_ym_catalog": {
        "task": "tasks.history.ym_catalog_snapshot",
        "schedule": crontab(minute="42", hour="*/2"),
    },
    # must finish before maintenance_prune_raw (02:00) may delete anything
    "history_backfill_raw": {
        "task": "tasks.history.backfill_raw_archive",
        "schedule": crontab(minute="30", hour="1"),
    },
    "exports_prune": {
        "task": "tasks.exports.prune_exports",
        "schedule": crontab(minute="40", hour="2"),
    },
    "bridge_sync_bormosklad": {
        "task": "tasks.bridge.sync_bormosklad_bridge",
        "schedule": crontab(minute="*/30"),
    },
    "bridge_push_closed_realizations": {
        "task": "tasks.bridge.push_closed_realizations",
        "schedule": crontab(minute="15", hour="4"),
    },
    "cashflow_check_cash_gaps": {
        "task": "tasks.cashflow.check_cash_gaps",
        "schedule": crontab(minute="15", hour="8"),
    },
}

if any(k.startswith("OZON_QUOTA_") and v in ("enforce", "pause") for k, v in _os.environ.items()):
    beat_schedule["ozon_quota_recovery"] = {"task": "tasks.ozon_collect.recover", "schedule": 5.0}

# Only managed snapshot schedules use the same interval as the UI.
if _os.getenv("OZON_QUOTA_STOCKS", _os.getenv("OZON_QUOTA_MODE")) == "enforce":
    beat_schedule["ozon_stocks_snapshot"]["schedule"] = 60.0
