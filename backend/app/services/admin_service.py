"""Service layer for admin operations."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import clickhouse_connect
import structlog
from app.core.config import Settings
from app.db.ch import query_dicts
from app.models.admin import (
    ActionQueueResponse,
    AdminRequestContext,
    BackfillRequest,
    BuildMartsBackfillRequest,
    BuildMartsRecentRequest,
    PruneOldRawRequest,
    RunAutomationRulesRequest,
    TransformBackfillRequest,
    TransformRecentRequest,
)
from app.services.sql_loader import load_sql
from app.services.task_queue import get_producer

_QUERIES_DIR = Path(__file__).resolve().parents[1] / "db" / "queries"
LOGGER = structlog.get_logger(__name__)


def _load_sql(name: str) -> str:
    return load_sql(_QUERIES_DIR, name)


class AdminService:
    def __init__(self, client: clickhouse_connect.driver.Client, settings: Settings) -> None:
        self.client = client
        # Shared per-process producer (authenticated Redis URL, pooled connections).
        self.celery = get_producer(settings)

    def watermarks(self) -> list[dict[str, Any]]:
        return query_dicts(self.client, _load_sql("admin_watermarks.sql"))

    def task_runs(self, limit: int) -> list[dict[str, Any]]:
        return query_dicts(self.client, _load_sql("admin_task_runs.sql"), {"limit": limit})

    def audit_read(
        self,
        *,
        action: str,
        audit: AdminRequestContext,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._log_audit(event="admin_read", action=action, audit=audit, details=details or {})

    def _log_audit(
        self,
        *,
        event: str,
        action: str,
        audit: AdminRequestContext,
        details: dict[str, Any],
    ) -> None:
        LOGGER.info(
            event,
            action=action,
            path=audit.path,
            method=audit.method,
            remote_addr=audit.remote_addr,
            forwarded_for=audit.forwarded_for,
            user_agent=audit.user_agent,
            details=details,
        )
        try:
            self.client.command(
                """
                INSERT INTO sys_audit_log
                (event, action, path, method, remote_addr, forwarded_for, user_agent, details_json,
                 actor, request_id)
                VALUES (%(event)s, %(action)s, %(path)s, %(method)s,
                        %(remote_addr)s, %(forwarded_for)s, %(user_agent)s, %(details_json)s,
                        %(actor)s, %(request_id)s)
                """,
                parameters={
                    "event": event,
                    "action": action,
                    "path": audit.path,
                    "method": audit.method,
                    "remote_addr": audit.remote_addr,
                    "forwarded_for": audit.forwarded_for,
                    "user_agent": audit.user_agent,
                    "details_json": json.dumps(details, ensure_ascii=True),
                    "actor": "platform-admin",
                    "request_id": audit.request_id or "",
                },
            )
        except Exception:
            LOGGER.warning("audit_write_failed", event=event, action=action)

    def _queue_task(
        self,
        *,
        action: str,
        task_name: str,
        args: list[Any] | None = None,
        kwargs: dict[str, Any] | None = None,
        audit: AdminRequestContext,
        parameters: dict[str, Any] | None = None,
    ) -> ActionQueueResponse:
        async_result = self.celery.send_task(
            task_name,
            args=args,
            kwargs=kwargs,
            ignore_result=True,
            headers={"request_id": audit.request_id} if audit.request_id else None,
        )
        payload = ActionQueueResponse(
            action=action,
            task_name=task_name,
            task_id=async_result.id,
            queued_at=datetime.now(UTC).isoformat(),
            parameters=parameters or {},
        )
        self._log_audit(
            event="admin_action_queued",
            action=action,
            audit=audit,
            details=payload.model_dump(mode="json"),
        )
        return payload

    def queue_backfill(
        self,
        payload: BackfillRequest,
        audit: AdminRequestContext,
    ) -> ActionQueueResponse:
        mapping = {
            ("wb", "sales"): "tasks.wb_collect.wb_sales_backfill_days",
            ("wb", "orders"): "tasks.wb_collect.wb_orders_backfill_days",
            ("wb", "funnel"): "tasks.wb_collect.wb_funnel_backfill_days",
            ("wb", "ads"): "tasks.wb_collect.wb_ads_daily",
            ("ozon", "postings"): "tasks.ozon_collect.ozon_postings_backfill_days",
            ("ozon", "finance"): "tasks.ozon_collect.ozon_finance_backfill_days",
            ("ozon", "balance"): "tasks.ozon_collect.ozon_finance_balance_backfill_days",
            ("ozon", "ads"): "tasks.ozon_collect.ozon_ads_daily",
            ("wb", "finance"): "tasks.wb_collect.wb_finance_report_backfill_days",
            ("ym", "orders"): "tasks.ym_collect.ym_orders_backfill_days",
            ("ym", "sales"): "tasks.ym_collect.ym_orders_backfill_days",
            ("ym", "funnel"): "tasks.ym_collect.ym_funnel_backfill_days",
            ("ym", "finance"): "tasks.ym_collect.ym_finance_backfill_days",
            ("ym", "ads"): "tasks.ym_collect.ym_ads_backfill_days",
            ("marts", "build"): "tasks.marts.build_marts_backfill_days",
        }
        task_name = mapping[(payload.marketplace.value, payload.dataset.value)]
        use_kwargs = payload.marketplace.value == "ozon" and payload.dataset.value == "ads"
        task_kwargs: dict[str, Any] = {"days": payload.days} if use_kwargs else {}
        if payload.account_id:
            task_kwargs["account_id"] = payload.account_id
        return self._queue_task(
            action="backfill",
            task_name=task_name,
            args=[] if use_kwargs else [payload.days],
            kwargs=task_kwargs,
            audit=audit,
            parameters=payload.model_dump(mode="json", exclude_none=True),
        )

    def queue_ym_backfill_chain(
        self, payload: BackfillRequest, audit: AdminRequestContext
    ) -> ActionQueueResponse:
        if payload.marketplace.value == "ym":
            task_kwargs = {"account_id": payload.account_id} if payload.account_id else {}
            return self._queue_task(
                action="backfill_pipeline",
                task_name="tasks.ym_collect.ym_backfill_pipeline",
                args=[payload.dataset.value, payload.days],
                kwargs=task_kwargs,
                audit=audit,
                parameters=payload.model_dump(mode="json", exclude_none=True),
            )
        return self.queue_backfill(payload, audit)

    def queue_transform_recent(
        self,
        _: TransformRecentRequest,
        audit: AdminRequestContext,
    ) -> ActionQueueResponse:
        return self._queue_task(
            action="transform_recent",
            task_name="tasks.transforms.transform_all_recent",
            args=[],
            kwargs={},
            audit=audit,
        )

    def queue_transform_backfill(
        self,
        payload: TransformBackfillRequest,
        audit: AdminRequestContext,
    ) -> ActionQueueResponse:
        return self._queue_task(
            action="transform_backfill",
            task_name="tasks.transforms.transform_backfill_days",
            args=[payload.days],
            kwargs={},
            audit=audit,
            parameters=payload.model_dump(mode="json"),
        )

    def queue_marts_recent(
        self,
        _: BuildMartsRecentRequest,
        audit: AdminRequestContext,
    ) -> ActionQueueResponse:
        return self._queue_task(
            action="marts_recent",
            task_name="tasks.marts.build_marts_recent",
            args=[],
            kwargs={},
            audit=audit,
        )

    def queue_marts_backfill(
        self,
        payload: BuildMartsBackfillRequest,
        audit: AdminRequestContext,
    ) -> ActionQueueResponse:
        return self._queue_task(
            action="marts_backfill",
            task_name="tasks.marts.build_marts_backfill_days",
            args=[payload.days],
            kwargs={},
            audit=audit,
            parameters=payload.model_dump(mode="json"),
        )

    def queue_run_automation_rules(
        self,
        _: RunAutomationRulesRequest,
        audit: AdminRequestContext,
    ) -> ActionQueueResponse:
        return self._queue_task(
            action="run_automation_rules",
            task_name="tasks.maintenance.run_automation_rules",
            args=[],
            kwargs={},
            audit=audit,
        )

    def queue_prune_old_raw(
        self,
        payload: PruneOldRawRequest,
        audit: AdminRequestContext,
    ) -> ActionQueueResponse:
        return self._queue_task(
            action="prune_old_raw",
            task_name="tasks.maintenance.prune_old_raw",
            args=[payload.days],
            kwargs={},
            audit=audit,
            parameters=payload.model_dump(mode="json"),
        )
