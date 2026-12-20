"""Cashflow worker tasks — 30-day cash-gap detector, actionable task creator & Telegram alert."""

from __future__ import annotations

import os
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import app as _app_pkg
import structlog

_WORKERS_APP_DIR = str(Path(__file__).resolve().parents[1])
if Path(_WORKERS_APP_DIR).is_dir() and _WORKERS_APP_DIR not in _app_pkg.__path__:
    _app_pkg.__path__.append(_WORKERS_APP_DIR)

from app.utils.celery_helpers import shared_task  # noqa: E402
from app.utils.events import emit_event  # noqa: E402
from app.utils.runtime import get_ch_client, log_task_run, new_run_context  # noqa: E402
from clickhouse_connect.driver import Client  # noqa: E402

from automation.actions.telegram import TelegramAction  # noqa: E402
from common.insights import (  # noqa: E402
    ACTIVE_STATUSES,
    DISMISS_SUPPRESSION_DAYS,
    TASK_INSERT,
    dedupe_key,
)

LOGGER = structlog.get_logger(__name__)
CHECK_CASH_GAPS_TASK_NAME = "tasks.cashflow.check_cash_gaps"


def _ensure_backend_importable() -> None:
    """Ensure PEP 420 namespace package ``app`` also resolves ``backend/app`` modules."""
    backend_app = str(Path(__file__).resolve().parents[3] / "backend" / "app")
    if Path(backend_app).is_dir() and backend_app not in _app_pkg.__path__:
        _app_pkg.__path__.append(backend_app)


def _organization_ids(client: Client) -> list[str]:
    try:
        rows = client.query(
            "SELECT DISTINCT organization_id FROM dim_organization FINAL"
        ).result_rows
        return [str(r[0]) for r in rows if r and r[0]] or ["default"]
    except Exception:
        return ["default"]


def _existing_cash_gap_dedupe_keys(client: Client, org_id: str) -> set[str]:
    rows = client.query(
        "SELECT DISTINCT dedupe_key FROM dim_actionable_task FINAL"
        " WHERE organization_id = {oid:String} AND dedupe_key != ''"
        " AND (status IN {active:Array(String)}"
        "      OR (status = 'dismissed'"
        "          AND resolved_at >= now() - toIntervalDay({days:UInt16})))",
        parameters={
            "oid": org_id,
            "active": list(ACTIVE_STATUSES),
            "days": DISMISS_SUPPRESSION_DAYS,
        },
    ).result_rows
    return {str(row[0]) for row in rows}


@shared_task(name=CHECK_CASH_GAPS_TASK_NAME)
def check_cash_gaps() -> dict[str, Any]:
    """Scan active organizations for 30-day projected cash gaps and emit idempotent alerts."""
    _ensure_backend_importable()
    from app.services.cashflow_service import CashflowService

    run_id, started_at = new_run_context()
    client = get_ch_client()
    now = datetime.now(UTC).replace(microsecond=0)
    stats: Counter[str] = Counter(
        {
            "orgs_scanned": 0,
            "gaps_detected": 0,
            "tasks_created": 0,
            "skipped_dedupe": 0,
            "telegram_sent": 0,
            "org_errors": 0,
            "telegram_errors": 0,
        }
    )

    telegram = TelegramAction(
        bot_token=os.getenv("TG_BOT_TOKEN", ""),
        chat_id=os.getenv("TG_CHAT_ID", ""),
    )

    try:
        for org_id in _organization_ids(client):
            stats["orgs_scanned"] += 1
            try:
                cal = CashflowService(client, org_id).get_calendar(horizon_days=30)
            except Exception:
                LOGGER.exception("cash_gap_check_org_failed", organization_id=org_id)
                stats["org_errors"] += 1
                continue

            if not cal.has_cash_gap or not cal.cash_gaps:
                continue

            stats["gaps_detected"] += len(cal.cash_gaps)
            first_gap = cal.cash_gaps[0]
            first_gap_date = first_gap.start_date.isoformat()
            cash_account_scope = "all"
            key = dedupe_key(
                org_id,
                "cash_gap",
                "all",
                cash_account_scope,
                first_gap_date,
                None,
            )

            known = _existing_cash_gap_dedupe_keys(client, org_id)
            if key in known:
                stats["skipped_dedupe"] += 1
                continue

            drivers_str = (
                ", ".join(first_gap.drivers[:3]) if first_gap.drivers else "плановые списания"
            )
            title = f"Кассовый разрыв с {first_gap_date}: -{first_gap.shortfall_rub:,.0f} ₽"
            description = (
                f"На горизонте 30 дней прогнозируется дефицит средств с "
                f"{first_gap.start_date.isoformat()} "
                f"по {first_gap.end_date.isoformat()} (минимум {first_gap.min_balance_rub:,.2f} ₽ "
                f"на {first_gap.worst_date.isoformat()}). Основные причины: {drivers_str}."
            )
            params: dict[str, Any] = {
                "task_id": str(uuid.uuid4()),
                "organization_id": org_id,
                "trigger_type": "cash_gap",
                "marketplace": "all",
                "account_id": cash_account_scope,
                "product_id": first_gap_date,
                "campaign_id": None,
                "title": title,
                "description": description,
                "priority": "high",
                "status": "open",
                "dedupe_key": key,
                "created_at": now,
                "resolved_at": None,
            }
            client.command(TASK_INSERT, parameters=params)
            stats["tasks_created"] += 1

            emit_event(
                org_id,
                "insight.created",
                {
                    "count": 1,
                    "tasks": [
                        {
                            "task_id": params["task_id"],
                            "trigger_type": "cash_gap",
                            "title": title,
                            "priority": "high",
                        }
                    ],
                },
            )

            if telegram.enabled:
                msg = f"⚠️ *{title}*\nОрганизация: `{org_id}`\n{description}"  # noqa: RUF001
                try:
                    telegram.execute("cash_gap", {"organization_id": org_id}, msg)
                    stats["telegram_sent"] += 1
                except Exception:
                    LOGGER.warning(
                        "cash_gap_telegram_failed", organization_id=org_id, exc_info=True
                    )
                    stats["telegram_errors"] += 1

        status_label = "partial" if stats["org_errors"] else "success"
        log_task_run(
            client,
            CHECK_CASH_GAPS_TASK_NAME,
            run_id,
            started_at,
            status_label,
            int(stats["tasks_created"]),
            (
                f"cash gap check complete (gaps={stats['gaps_detected']}, "
                f"created={stats['tasks_created']})"
            ),
            meta=dict(stats),
        )
        LOGGER.info("cash_gaps_checked", **stats)
        return {"run_id": run_id, "status": status_label, **stats}
    finally:
        telegram.close()
