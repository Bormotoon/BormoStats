"""Maintenance and automation tasks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import structlog
from app.utils.celery_helpers import shared_task
from app.utils.data_quality import collect_data_quality_metrics, evaluate_data_quality
from app.utils.history_archive import backfill_done
from app.utils.history_store import history_enabled
from app.utils.metrics import observe_data_quality
from app.utils.runtime import get_ch_client, log_task_run, new_run_context

from automation.actions.telegram import TelegramAction
from automation.engine import run_rules

LOGGER = structlog.get_logger(__name__)


@shared_task(name="tasks.maintenance.run_automation_rules")
def run_automation_rules() -> dict[str, object]:
    root = Path(__file__).resolve().parents[3]
    rules_dir = root / "automation" / "rules"

    actions = {
        "telegram": TelegramAction(
            bot_token=os.getenv("TG_BOT_TOKEN", ""),
            chat_id=os.getenv("TG_CHAT_ID", ""),
        )
    }

    client = get_ch_client()
    report = run_rules(client=client, rules_dir=rules_dir, actions=actions)
    return report


@shared_task(name="tasks.maintenance.prune_old_raw")
def prune_old_raw(days: int = 120) -> dict[str, Any]:
    keep_days = max(30, min(days, 3650))
    client = get_ch_client()
    tables = [
        ("raw_wb_sales", "event_ts"),
        ("raw_wb_orders", "event_ts"),
        ("raw_wb_stocks", "snapshot_ts"),
        ("raw_wb_funnel_daily", "day"),
        ("raw_wb_ads_daily", "day"),
        ("raw_ozon_postings", "created_at"),
        ("raw_ozon_posting_items", "ingested_at"),
        ("raw_ozon_stocks", "snapshot_ts"),
        ("raw_ozon_ads_daily", "day"),
        ("raw_ozon_finance_ops", "operation_ts"),
        ("raw_ym_orders", "created_at"),
        ("raw_ym_order_stats", "created_at"),
        ("raw_ym_delivered_snapshots", "updated_at"),
        ("raw_ym_stocks", "snapshot_ts"),
        ("raw_ym_prices", "snapshot_ts"),
        ("raw_ym_tariff_quotes", "snapshot_ts"),
        ("raw_ym_offer_mappings", "ingested_at"),
        ("raw_ym_funnel", "day"),
        ("raw_ym_ads", "day"),
        ("raw_ym_ads_offers", "date_from"),
        ("raw_ym_finance", "event_date"),
        ("raw_ym_netting_bonuses", "event_date"),
        ("raw_ym_marketplace_services", "event_date"),
        ("raw_ozon_realization_reports", "month"),
        ("raw_ozon_sku_ad_reports", "day"),
        ("raw_ozon_cis_buyouts", "day"),
        ("raw_ozon_campaigns", "ingested_at"),
        ("raw_ozon_funnel_import", "day"),
    ]
    pruned = 0
    unarchived: list[str] = []
    for table, column in tables:
        # the history store keeps every version of each row, but only once the rows that
        # predate it were imported; until then pruning would destroy the only copy
        if history_enabled() and not backfill_done(client, table):
            unarchived.append(table)
            continue
        pruned += 1
        client.command(
            f"ALTER TABLE {table} DELETE WHERE {column} < now() - toIntervalDay(%(days)s)",
            parameters={"days": keep_days},
        )
    if unarchived:
        LOGGER.warning("prune_old_raw skipped tables not yet archived: %s", unarchived)
    return {"retention_days": keep_days, "tables": pruned, "skipped_unarchived": unarchived}


@shared_task(name="tasks.maintenance.run_data_quality_checks")
def run_data_quality_checks() -> dict[str, object]:
    task_name = "tasks.maintenance.run_data_quality_checks"
    run_id, started_at = new_run_context()
    client = get_ch_client()
    failure_logged = False

    try:
        issues = evaluate_data_quality(client)
        try:
            observe_data_quality(collect_data_quality_metrics(client), issues)
        except Exception as exc:
            LOGGER.warning("data_quality_metrics_failed", error=str(exc))
        report: dict[str, object] = {
            "status": "failed" if issues else "success",
            "issue_count": len(issues),
            "issues": [issue.as_meta() for issue in issues],
        }
        if issues:
            for issue in issues:
                LOGGER.warning(
                    "data_quality_issue_detected",
                    check=issue.check,
                    failures=issue.failures,
                    summary=issue.summary,
                    samples=issue.samples,
                )
            summary = "; ".join(f"{issue.check}={issue.failures}" for issue in issues)
            log_task_run(
                client,
                task_name,
                run_id,
                started_at,
                "failed",
                0,
                f"data quality failures detected: {summary}",
                meta=report,
            )
            failure_logged = True
            raise RuntimeError(summary)

        log_task_run(
            client,
            task_name,
            run_id,
            started_at,
            "success",
            0,
            "data quality checks passed",
            meta=report,
        )
        return report
    except Exception as exc:
        if not failure_logged:
            log_task_run(
                client,
                task_name,
                run_id,
                started_at,
                "failed",
                0,
                str(exc),
                meta={"status": "failed", "issue_count": 0, "issues": []},
            )
        raise
