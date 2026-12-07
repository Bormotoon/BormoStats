"""Manual and scheduled dataset synchronization management service."""

from __future__ import annotations

import contextlib
import json
import uuid
from datetime import UTC, date, datetime
from typing import Any

import structlog
from app.core.config import Settings
from app.services.task_queue import get_producer
from clickhouse_connect.driver import Client
from redis import Redis

LOGGER = structlog.get_logger(__name__)

YM_DATASETS: dict[str, dict[str, Any]] = {
    "catalog": {
        "label": "Каталог и карточки товаров",
        "task": "tasks.ym_collect.ym_offer_mappings_snapshot",
        "source": "ym_catalog",
        "default_interval": 120,
        "backfill": False,
        "mandatory": True,
    },
    "prices": {
        "label": "Цены и тарифы",
        "task": "tasks.ym_collect.ym_prices_snapshot",
        "source": "ym_prices",
        "default_interval": 120,
        "backfill": False,
        "mandatory": False,
    },
    "stocks": {
        "label": "Остатки на складах",
        "task": "tasks.ym_collect.ym_stocks_snapshot",
        "source": "ym_stocks",
        "default_interval": 60,
        "backfill": False,
        "mandatory": False,
    },
    "orders": {
        "label": "Заказы и продажи",
        "task": "tasks.ym_collect.ym_orders_backfill_days",
        "source": "ym_orders",
        "default_interval": 30,
        "backfill": True,
        "mandatory": True,
    },
    "finance": {
        "label": "Финансовый отчёт (united-netting)",
        "task": "tasks.ym_collect.ym_finance_backfill_days",
        "source": "ym_finance",
        "default_interval": 180,
        "backfill": True,
        "mandatory": True,
    },
    "ads": {
        "label": "Реклама и продвижение (shows-boost)",
        "task": "tasks.ym_collect.ym_ads_backfill_days",
        "source": "ym_ads",
        "default_interval": 180,
        "backfill": True,
        "mandatory": True,
    },
    "funnel": {
        "label": "Воронка продаж (shows-sales)",
        "task": "tasks.ym_collect.ym_funnel_backfill_days",
        "source": "ym_funnel",
        "default_interval": 180,
        "backfill": True,
        "mandatory": False,
    },
}

STATUS_LABELS_RU = {
    "not_run": "не запускался",
    "queued": "в очереди",
    "running": "выполняется",
    "completed": "завершён",
    "partial": "завершён частично",
    "failed": "ошибка",
    "rate_limited": "ожидание лимита API",
}


def _map_task_status(raw_status: str) -> str:
    norm = (raw_status or "").strip().lower()
    if norm in {"success", "completed", "ok"}:
        return "completed"
    if norm in {"partial", "rate_limited", "failed", "queued", "running"}:
        return norm
    return "not_run"


def _sanitize_error(msg: str) -> str:
    text = (msg or "").strip()
    if not text:
        return ""
    # Strip potential API keys / tokens from error strings
    for marker in ("Api-Key", "Authorization", "Bearer "):
        if marker in text:
            return "Ошибка обращения к API маркетплейса (подробности скрыты)."
    return text[:400]


class SyncService:
    def __init__(
        self,
        ch: Client,
        settings: Settings,
        organization_id: str,
        redis_client: Redis | None = None,
    ) -> None:
        self._ch = ch
        self._settings = settings
        self._org = organization_id
        self._redis = redis_client

    def status(self) -> dict[str, Any]:
        runs_by_task: dict[str, dict[str, Any]] = {}
        last_success_by_task: dict[str, str] = {}
        try:
            rows = self._ch.query(
                "SELECT task_name, run_id, status, started_at, finished_at, rows_ingested,"
                " message, meta_json"
                " FROM sys_task_runs"
                " WHERE startsWith(task_name, 'tasks.ym_collect.')"
                " OR startsWith(task_name, 'tasks.transforms.')"
                " OR startsWith(task_name, 'tasks.marts.')"
                " ORDER BY finished_at DESC LIMIT 200"
            ).result_rows
            for tname, rid, st, st_at, fin_at, r_cnt, msg, meta_raw in rows:
                tname_s = str(tname)
                if tname_s not in runs_by_task:
                    meta = {}
                    if meta_raw:
                        try:
                            meta = json.loads(str(meta_raw))
                        except Exception:
                            meta = {}
                    runs_by_task[tname_s] = {
                        "run_id": str(rid),
                        "status": _map_task_status(str(st)),
                        "started_at": str(st_at) if st_at else None,
                        "finished_at": str(fin_at) if fin_at else None,
                        "rows_ingested": int(r_cnt or 0),
                        "message": _sanitize_error(str(msg or "")),
                        "meta": meta,
                    }
                if str(st) in {"success", "completed"} and tname_s not in last_success_by_task:
                    last_success_by_task[tname_s] = str(fin_at) if fin_at else ""
        except Exception:
            LOGGER.exception("sync_status_query_failed", organization_id=self._org)

        datasets_out: list[dict[str, Any]] = []
        mandatory_statuses: list[str] = []
        for ds_key, cfg in YM_DATASETS.items():
            task_name = cfg["task"]
            recent_task = task_name.replace("_backfill_days", "_recent")
            latest = runs_by_task.get(task_name) or runs_by_task.get(recent_task)
            last_ok = (
                last_success_by_task.get(task_name) or last_success_by_task.get(recent_task) or None
            )
            st = latest["status"] if latest else "not_run"
            meta = latest["meta"] if latest else {}
            if cfg["mandatory"]:
                mandatory_statuses.append(st)
            datasets_out.append(
                {
                    "dataset": ds_key,
                    "label": cfg["label"],
                    "status": st,
                    "status_label": STATUS_LABELS_RU.get(st, st),
                    "period_from": meta.get("completed_from") or meta.get("from"),
                    "period_to": meta.get("completed_to") or meta.get("to"),
                    "started_at": latest["started_at"] if latest else None,
                    "finished_at": latest["finished_at"] if latest else None,
                    "rows_ingested": latest["rows_ingested"] if latest else 0,
                    "last_success_at": last_ok,
                    "next_retry_at": meta.get("next_retry_at"),
                    "error_message": (
                        latest["message"]
                        if latest and st in {"failed", "rate_limited", "partial"}
                        else ""
                    ),
                    "run_id": latest["run_id"] if latest else None,
                }
            )

        if any(s in {"rate_limited", "partial", "failed"} for s in mandatory_statuses):
            overall = "partial"
            overall_label = "Обновлён частично (неполные данные)"
        elif all(s == "completed" for s in mandatory_statuses):
            overall = "complete"
            overall_label = "Полностью обновлён"
        elif any(s in {"queued", "running"} for s in mandatory_statuses):
            overall = "running"
            overall_label = "Выполняется обновление"
        else:
            overall = "partial"
            overall_label = "Обновлён частично (неполные данные)"

        return {
            "marketplace": "ym",
            "overall_status": overall,
            "overall_label": overall_label,
            "datasets": datasets_out,
        }

    def run_sync(
        self,
        *,
        marketplace: str,
        datasets: list[str],
        date_from: date | None = None,
        date_to: date | None = None,
        days: int = 30,
    ) -> dict[str, Any]:
        if marketplace != "ym":
            raise ValueError(
                f"Неподдерживаемый маркетплейс для ручной синхронизации: {marketplace}"
            )
        today = date.today()
        if date_from and date_to and date_to >= date_from:
            resolved_days = max(
                1,
                min(max((today - date_from).days + 1, (date_to - date_from).days + 1), 365),
            )
        elif date_from:
            resolved_days = max(1, min((today - date_from).days + 1, 365))
        else:
            resolved_days = max(1, min(days, 365))

        selected = [d for d in datasets if d in YM_DATASETS]
        if not selected:
            selected = list(YM_DATASETS.keys())

        celery = get_producer(self._settings)
        results: list[dict[str, Any]] = []
        any_new_queued = False

        for ds in selected:
            cfg = YM_DATASETS[ds]
            lock_key = f"sync:run:{self._org}:{marketplace}:{ds}:{resolved_days}"
            existing_run_id = None
            if self._redis is not None:
                try:
                    raw_val = self._redis.get(lock_key)
                    if raw_val:
                        existing_run_id = (
                            raw_val.decode("utf-8") if isinstance(raw_val, bytes) else str(raw_val)
                        )
                except Exception:
                    existing_run_id = None

            if existing_run_id:
                results.append(
                    {
                        "dataset": ds,
                        "label": cfg["label"],
                        "status": "queued",
                        "run_id": existing_run_id,
                        "deduplicated": True,
                        "message": "Задача уже выполняется или находится в очереди.",
                    }
                )
                continue

            task_kwargs: dict[str, Any] = {"days": resolved_days} if cfg["backfill"] else {}
            if cfg["backfill"] and date_from is not None:
                task_kwargs["date_from"] = date_from.isoformat()
            if cfg["backfill"] and date_to is not None:
                task_kwargs["date_to"] = date_to.isoformat()
            run_id = str(uuid.uuid4())
            if self._redis is not None:
                with contextlib.suppress(Exception):
                    self._redis.set(lock_key, run_id, nx=True, ex=600)
            celery.send_task(cfg["task"], kwargs=task_kwargs, task_id=run_id)
            any_new_queued = True
            results.append(
                {
                    "dataset": ds,
                    "label": cfg["label"],
                    "status": "queued",
                    "run_id": run_id,
                    "deduplicated": False,
                    "message": "Задача поставлена в очередь.",
                }
            )

        if any_new_queued and any(YM_DATASETS[d]["backfill"] for d in selected):
            celery.send_task(
                "tasks.transforms.transform_backfill_days",
                kwargs={"days": resolved_days},
                countdown=15,
            )
            celery.send_task(
                "tasks.marts.build_marts_backfill_days",
                kwargs={"days": resolved_days},
                countdown=30,
            )

        return {
            "marketplace": marketplace,
            "days": resolved_days,
            "runs": results,
        }

    def get_settings(self) -> list[dict[str, Any]]:
        saved: dict[str, dict[str, Any]] = {}
        try:
            rows = self._ch.query(
                "SELECT dataset, enabled, interval_minutes, history_days, overlap_days, updated_at"
                " FROM sys_sync_settings FINAL"
                " WHERE organization_id = {oid:String} AND marketplace = 'ym'",
                parameters={"oid": self._org},
            ).named_results()
            for r in rows:
                saved[str(r["dataset"])] = {
                    "enabled": bool(r["enabled"]),
                    "interval_minutes": int(r["interval_minutes"]),
                    "history_days": int(r["history_days"]),
                    "overlap_days": int(r["overlap_days"]),
                    "updated_at": str(r["updated_at"]),
                }
        except Exception:
            LOGGER.debug("sync_settings_read_fallback", organization_id=self._org)

        return [
            {
                "marketplace": "ym",
                "dataset": ds,
                "label": cfg["label"],
                "enabled": saved.get(ds, {}).get("enabled", True),
                "interval_minutes": saved.get(ds, {}).get(
                    "interval_minutes", cfg["default_interval"]
                ),
                "history_days": saved.get(ds, {}).get("history_days", 30),
                "overlap_days": saved.get(ds, {}).get("overlap_days", 3),
                "updated_at": saved.get(ds, {}).get("updated_at"),
            }
            for ds, cfg in YM_DATASETS.items()
        ]

    def update_settings(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = datetime.now(UTC).replace(tzinfo=None)
        for item in items:
            ds = str(item.get("dataset") or "")
            if ds not in YM_DATASETS:
                continue
            enabled = 1 if item.get("enabled", True) else 0
            interval = max(15, min(int(item.get("interval_minutes", 60)), 1440))
            history = max(1, min(int(item.get("history_days", 30)), 365))
            overlap = max(0, min(int(item.get("overlap_days", 3)), 30))
            self._ch.command(
                "INSERT INTO sys_sync_settings"
                " (organization_id, marketplace, dataset, enabled, interval_minutes,"
                " history_days, overlap_days, updated_at)"
                " VALUES ({oid:String}, 'ym', {ds:String}, {en:UInt8}, {iv:UInt32},"
                " {hd:UInt16}, {od:UInt16}, {ts:DateTime})",
                parameters={
                    "oid": self._org,
                    "ds": ds,
                    "en": enabled,
                    "iv": interval,
                    "hd": history,
                    "od": overlap,
                    "ts": now,
                },
            )
        return self.get_settings()
