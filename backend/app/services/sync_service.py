"""Manual and scheduled dataset synchronization management service."""

from __future__ import annotations

import contextlib
import math
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Any

import structlog
from app.core.config import Settings
from app.services import ozon_sync_status
from app.services.task_queue import get_producer
from app.services.tenancy import filter_active_accounts
from clickhouse_connect.driver import Client
from redis import Redis

LOGGER = structlog.get_logger(__name__)

YM_REPORT_TYPES = {
    "finance": "united-netting",
    "marketplace_services": "united-marketplace-services",
    "funnel": "shows-sales",
}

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
    "marketplace_services": {
        "label": "Стоимость услуг (united-marketplace-services)",
        "task": "tasks.ym_collect.ym_marketplace_services_collect",
        "source": "ym_marketplace_services",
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

WB_DATASETS: dict[str, dict[str, Any]] = {
    "stocks": {
        "label": "Остатки на складах",
        "task": "tasks.wb_collect.wb_stocks_snapshot",
        "source": "wb_stocks",
        "default_interval": 60,
        "backfill": False,
        "mandatory": False,
    },
    "orders": {
        "label": "Заказы и продажи",
        "task": "tasks.wb_collect.wb_sales_backfill_days",
        "extra_tasks": ["tasks.wb_collect.wb_orders_backfill_days"],
        "source": "wb_sales",
        "default_interval": 30,
        "backfill": True,
        "mandatory": True,
    },
    "finance": {
        "label": "Финансовый отчёт реализации (reportDetailByPeriod)",
        "task": "tasks.wb_collect.wb_finance_report_backfill_days",
        "source": "wb_finance_report",
        "default_interval": 180,
        "backfill": True,
        "mandatory": True,
    },
    "funnel": {
        "label": "Воронка продаж",
        "task": "tasks.wb_collect.wb_funnel_backfill_days",
        "source": "wb_funnel",
        "default_interval": 180,
        "backfill": True,
        "mandatory": False,
    },
    "ads": {
        "label": "Реклама и продвижение (WB Продвижение)",
        "task": "tasks.wb_collect.wb_ads_daily",
        "source": "wb_ads",
        "default_interval": 180,
        "backfill": True,
        "mandatory": True,
    },
}

OZON_DATASETS: dict[str, dict[str, Any]] = {
    "stocks": {
        "label": "Остатки на складах",
        "task": "tasks.ozon_collect.ozon_stocks_snapshot",
        "source": "ozon_stocks",
        "default_interval": 60,
        "backfill": False,
        "mandatory": False,
    },
    "orders": {
        "label": "Заказы и отправления FBO/FBS",
        "task": "tasks.ozon_collect.ozon_postings_backfill_days",
        "source": "ozon_postings",
        "default_interval": 30,
        "backfill": True,
        "mandatory": True,
    },
    "finance": {
        "label": "Финансовые транзакции",
        "task": "tasks.ozon_collect.ozon_finance_backfill_days",
        "source": "ozon_finance",
        "default_interval": 180,
        "backfill": True,
        "mandatory": True,
    },
    "cis_buyouts": {
        "label": "Отчёты о выкупах в СНГ",
        "task": "tasks.ozon_collect.ozon_cis_buyouts_daily",
        "source": "ozon_cis_buyouts_daily",
        "default_interval": 180,
        "backfill": True,
        "mandatory": False,
    },
    "ads": {
        "label": "Реклама Ozon Performance",
        "task": "tasks.ozon_collect.ozon_ads_daily",
        "source": "ozon_ads",
        "default_interval": 180,
        "backfill": True,
        "mandatory": True,
    },
    "ads_sku": {
        "label": "Реклама по SKU",
        "task": "tasks.ozon_collect.ozon_sku_ad_reports_daily",
        "source": "ozon_sku_ad_reports_daily",
        "default_interval": 180,
        "backfill": True,
        "mandatory": False,
    },
}

DATASETS_BY_MARKETPLACE: dict[str, dict[str, dict[str, Any]]] = {
    "ym": YM_DATASETS,
    "wb": WB_DATASETS,
    "ozon": OZON_DATASETS,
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

SYNC_REASON_LABELS_RU: dict[str, str] = {
    "all_rows_unmatched_or_conflicted": (
        "Не удалось сопоставить ни одну строку отчёта с магазином "
        "(неизвестный partnerId или конфликт). Проверьте YM_PARTNER_MAP и загрузку заказов."
    ),
    "partial_routing_unmatched_or_conflicted": (
        "Часть строк отчёта не удалось сопоставить с магазином "
        "(неизвестный заказ/partnerId или конфликт маршрутизации)."
    ),
    "routing_directory_unavailable": (
        "Не удалось загрузить справочник магазинов/заказов для маршрутизации отчёта."
    ),
    "all_rows_other_shops_with_sales": (
        "Все строки отчёта относятся к другим магазинам бизнеса, "
        "хотя по текущему магазину есть продажи."
    ),
    "empty_netting_with_sales": (
        "Финансовый отчёт за период пуст при наличии продаж — данные ещё не опубликованы площадкой."
    ),
    "empty_finance_with_sales": (
        "Финансовый отчёт за период пуст при наличии продаж — данные ещё не опубликованы площадкой."
    ),
    "empty_report_with_sales": (
        "Отчёт за период пуст при наличии продаж — данные ещё не опубликованы площадкой."
    ),
    "rate_limit_budget_exhausted": (
        "Исчерпан лимит повторных попыток из-за ограничений API площадки; "
        "синхронизация продолжится автоматически в следующем цикле."
    ),
    "rate_limited_420": "Превышен лимит запросов API площадки (HTTP 420), запланирован повтор.",
    "rate_limited_429": "Превышен лимит запросов API площадки (HTTP 429), запланирован повтор.",
}


def _humanize_sync_error(raw_msg: str, reason: str | None = None) -> str:
    cleaned = (raw_msg or "").strip()
    if cleaned in SYNC_REASON_LABELS_RU:
        return SYNC_REASON_LABELS_RU[cleaned]
    if not cleaned and reason and reason in SYNC_REASON_LABELS_RU:
        return SYNC_REASON_LABELS_RU[reason]
    return cleaned


def _map_task_status(raw_status: str) -> str:
    norm = (raw_status or "").strip().lower()
    if norm in {"success", "completed", "ok"}:
        return "completed"
    if norm in {"partial", "rate_limited", "failed", "queued", "running"}:
        return norm
    return "not_run"


def _sanitize_error(msg: str) -> str:
    from collectors.common.redaction import sanitize_error_message

    return sanitize_error_message(msg, max_len=400)


def _ym_notice(run: dict[str, Any]) -> str:
    if run["status"] == "completed":
        message = run.get("message") or ""
        if message.startswith("Предупреждение:"):
            return "warning"
        if message.startswith("Нет данных:"):
            return "no_data"
    return ""


def _finance_part_label(key: str) -> str:
    if key == "main":
        return "Операции"
    if key == "services":
        return "Стоимость услуг"
    return "Бонусы " + key.partition(":")[2]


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

    def _ym_business(self, account_id: str | None) -> str | None:
        from app.services.marketplace_credentials import connections

        try:
            conn = connections(self._ch, self._settings)["ym"]
            if not conn.account_ids or not conn.permits(
                account_id or conn.account_ids[0], self._org
            ):
                return None
            business = conn.value("YM_BUSINESS_ID")
            return business if business and business.isdigit() else None
        except Exception:
            LOGGER.warning("ym_quota_connection_unavailable")
            return None

    def _ym_quotas(self, account_id: str | None) -> dict[str, dict[str, Any]]:
        return self._business_quotas(self._ym_business(account_id))

    def _business_quotas(
        self, business: str | None, only: str | None = None
    ) -> dict[str, dict[str, Any]]:
        """Read deadlines without reserving quota. Only pilot data includes a queue."""
        from common.ym_quota import enabled, interval, read_quota

        if not business:
            return {}
        result: dict[str, dict[str, Any]] = {}
        keys: dict[str, str] = {}
        try:
            pilot = enabled(business)
            for dataset, kind in YM_REPORT_TYPES.items():
                if only and dataset != only:
                    continue
                result[dataset] = {"interval_seconds": interval(kind), "wait_seconds": None}
                if self._redis is None:
                    continue
                if pilot and kind != "shows-sales":
                    snapshot = read_quota(self._redis, business, kind, organization_id=self._org)
                    if snapshot is not None:
                        result[dataset] = snapshot
                    continue
                scope = business if kind == "shows-sales" else f"{self._org}:{business}"
                keys[dataset] = f"quota:ym:{kind}:scope:{scope}"
            if self._redis is not None and keys:
                values = self._redis.mget(list(keys.values()))
                now = datetime.now(UTC).timestamp()
                for dataset, value in zip(keys, values, strict=True):
                    # An absent deadline does not prove that the worker is idle.
                    if value is not None:
                        with contextlib.suppress(ValueError, TypeError, OverflowError):
                            result[dataset]["wait_seconds"] = max(0, math.ceil(float(value) - now))
        except Exception:
            LOGGER.warning("ym_quota_unavailable")
        return result

    def _finance_status(
        self, entry: dict[str, Any], account_id: str | None, *, services: bool = False
    ) -> None:
        try:
            from common.ym_finance_run import finance_run_for_main

            run = finance_run_for_main(entry["run_id"])
        except Exception:
            LOGGER.warning("ym_finance_status_unavailable")
            return
        if not run or run.get("organization_id") != self._org:
            return
        if account_id and run.get("account_id") and run["account_id"] != account_id:
            return
        parts = run["parts"]
        if not services and "main" not in parts:
            return
        if services:
            if "services" not in parts:
                return
            parts = {"services": parts["services"]}
            run = parts["services"]
            if run.get("rows") is not None:
                entry["rows_ingested"] = int(run["rows"])
        status = "running" if run["status"] == "pending" else _map_task_status(run["status"])
        if status == "not_run":
            return
        retry = run.get("next_retry_at")
        entry["status"] = status
        meta = entry["meta"]
        meta.update(next_retry_at=retry, retry_scheduled=bool(retry))
        if status == "completed":
            notices = [
                str(part.get("message") or "")
                for part in parts.values()
                if str(part.get("message") or "").startswith(("Предупреждение:", "Нет данных:"))
            ]
            if notices:
                notices.sort(key=lambda msg: not msg.startswith("Предупреждение:"))
                entry["message"] = _sanitize_error(" · ".join(dict.fromkeys(notices)))
            elif not _ym_notice(entry):
                entry["message"] = ""
            meta.update(reason=None, remaining_from=None, remaining_to=None)
            return
        details: list[str] = []
        for key, part in parts.items():
            if _map_task_status(part["status"]) == "completed":
                continue
            label = _finance_part_label(key)
            reason = part.get("reason")
            if not details:
                meta["reason"] = reason
                if key != "main":
                    meta.update(
                        remaining_from=part.get("date_from"), remaining_to=part.get("date_to")
                    )
            if reason == "rate_limit_budget_exhausted":
                label += " — попытки исчерпаны"
            elif reason in {"rate_limited_420", "quota_wait", "rate_limited"}:
                label += " — ожидание лимита API"
            elif part["status"] == "failed":
                label += " — ошибка загрузки"
            details.append(label)
        if details and not (len(details) == 1 and details[0] == "Операции" and entry["message"]):
            entry["message"] = ", ".join(details)

    _STATUS_SEVERITY: MappingProxyType[str, int] = MappingProxyType(
        {
            "waiting_quota": 4,
            "waiting_report": 2,
            "failed": 5,
            "rate_limited": 4,
            "partial": 3,
            "running": 2,
            "queued": 2,
            "not_run": 1,
            "completed": 0,
        }
    )

    def _build_marketplace_status(
        self,
        marketplace: str,
        runs_by_task: dict[str, dict[str, Any]],
        last_success_by_task: dict[str, str],
        *,
        finance_empty_with_orders: bool = False,
        runs_by_task_account: dict[tuple[str, str], dict[str, Any]] | None = None,
        mp_accounts: list[str] | None = None,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        catalog = DATASETS_BY_MARKETPLACE[marketplace]
        jobs = {}
        if marketplace == "ozon":
            jobs = ozon_sync_status.read_jobs(self._org, mp_accounts or [], account_id)
        datasets_out: list[dict[str, Any]] = []
        mandatory_statuses: list[str] = []
        all_statuses: list[str] = []
        accounts_list = [account_id] if account_id else (mp_accounts or [])
        by_acc_map = runs_by_task_account or {}

        for ds_key, cfg in catalog.items():
            task_name = cfg["task"]
            candidates = [
                task_name,
                task_name.replace("_backfill_days", "_recent"),
                task_name.replace("_backfill_days", "_incremental"),
                task_name.replace("_backfill_days", "_roll"),
                task_name.replace("_backfill_days", ""),
            ]
            per_acc_runs: list[tuple[str, dict[str, Any]]] = []
            # A scheduled finance run can finish after a manual backfill.
            ym_report = marketplace == "ym" and (ds_key in YM_REPORT_TYPES or ds_key == "ads")
            chronological = marketplace == "ozon" or ym_report

            def latest_time(run: dict[str, Any], by_time: bool = chronological) -> str:
                return (run.get("finished_at") or run.get("started_at") or "") if by_time else ""

            if len(accounts_list) > 1 and not account_id:
                for aid in accounts_list:
                    acc_latest = max(
                        (by_acc_map[(c, aid)] for c in candidates if (c, aid) in by_acc_map),
                        key=latest_time,
                        default=None,
                    )
                    if acc_latest is not None:
                        per_acc_runs.append((aid, acc_latest))
                    else:
                        per_acc_runs.append(
                            (
                                aid,
                                {
                                    "run_id": None,
                                    "status": "not_run",
                                    "started_at": None,
                                    "finished_at": None,
                                    "rows_ingested": 0,
                                    "message": "",
                                    "meta": {},
                                },
                            )
                        )

            latest = max(
                (runs_by_task[c] for c in candidates if c in runs_by_task),
                key=latest_time,
                default=None,
            )
            successes = [last_success_by_task[c] for c in candidates if last_success_by_task.get(c)]
            last_ok = max(successes) if chronological and successes else next(iter(successes), None)
            latest_for_dates: dict[str, Any] | None
            if len(per_acc_runs) > 1:
                worst_aid, worst_run = max(
                    per_acc_runs,
                    key=lambda item: self._STATUS_SEVERITY.get(str(item[1]["status"]), 1),
                )
                st = worst_run["status"]
                meta = worst_run["meta"]
                seen_run_ids: set[str] = set()
                rows_ingested = 0
                for _, r in per_acc_runs:
                    rid = str(r.get("run_id") or "")
                    if rid:
                        if rid in seen_run_ids:
                            continue
                        seen_run_ids.add(rid)
                    rows_ingested += int(r["rows_ingested"])
                err_msg = (
                    f"{worst_aid}: {worst_run['message']}"
                    if st in {"failed", "rate_limited", "partial"} and worst_run.get("message")
                    else ""
                )
                latest_for_dates = worst_run
            else:
                st = latest["status"] if latest else "not_run"
                meta = latest["meta"] if latest else {}
                rows_ingested = latest["rows_ingested"] if latest else 0
                err_msg = (
                    latest["message"]
                    if latest and st in {"failed", "rate_limited", "partial"}
                    else ""
                )
                latest_for_dates = latest

            if isinstance(meta.get("accounts"), dict) and not account_id:
                for sub_aid, sub_info in meta["accounts"].items():
                    if not isinstance(sub_info, dict):
                        continue
                    sub_st = _map_task_status(str(sub_info.get("status") or ""))
                    if self._STATUS_SEVERITY.get(sub_st, 1) > self._STATUS_SEVERITY.get(st, 1):
                        st = sub_st
                        if sub_info.get("error") or sub_info.get("reason"):
                            detail = sub_info.get("error") or sub_info.get("reason")
                            err_msg = f"{sub_aid}: {detail}"

            st_label = STATUS_LABELS_RU.get(st, st)
            if (
                ds_key == "finance"
                and st == "completed"
                and rows_ingested == 0
                and finance_empty_with_orders
                and not (ym_report and latest_for_dates and _ym_notice(latest_for_dates))
            ):
                st = "partial"
                st_label = "неполные данные (0 строк)"
                err_msg = (
                    "Финансовый отчёт вернул 0 строк за период, в котором есть заказы/продажи."
                )
            ds_entry: dict[str, Any] = {
                "dataset": ds_key,
                "label": cfg["label"],
                "status": st,
                "status_label": st_label,
                "period_from": meta.get("completed_from") or meta.get("from"),
                "period_to": meta.get("completed_to") or meta.get("to"),
                "requested_from": meta.get("requested_from"),
                "requested_to": meta.get("requested_to"),
                "remaining_windows": meta.get("remaining_windows"),
                "remaining_from": meta.get("remaining_from"),
                "remaining_to": meta.get("remaining_to"),
                "reason": meta.get("reason"),
                "retry_attempts": meta.get("retry_attempts"),
                "max_retry_attempts": meta.get("max_retry_attempts"),
                "retry_scheduled": meta.get("retry_scheduled"),
                "started_at": latest_for_dates["started_at"] if latest_for_dates else None,
                "finished_at": latest_for_dates["finished_at"] if latest_for_dates else None,
                "rows_ingested": rows_ingested,
                "last_success_at": last_ok,
                "next_retry_at": meta.get("next_retry_at"),
                "error_message": _humanize_sync_error(err_msg, meta.get("reason")),
                "run_id": latest_for_dates["run_id"] if latest_for_dates else None,
            }
            if ym_report and latest_for_dates and st == "completed":
                notices = [
                    (aid, r, kind)
                    for aid, r in (per_acc_runs or [("", latest_for_dates)])
                    if (kind := _ym_notice(r))
                ]
                if notices:
                    warning = any(kind == "warning" for _, _, kind in notices)
                    ds_entry["notice_kind"] = "warning" if warning else "no_data"
                    ds_entry["status_label"] = (
                        "Предупреждение"
                        if warning
                        else ("Нет данных" if not rows_ingested else "Часть данных отсутствует")
                    )
                    ds_entry["notice_message"] = " · ".join(
                        (f"{aid}: " if aid else "") + r["message"] for aid, r, _ in notices
                    )
            if per_acc_runs:
                ds_entry["accounts"] = [
                    {
                        "account_id": aid,
                        "status": r["status"],
                        "notice_kind": kind,
                        "notice_message": r["message"] if kind else "",
                        "status_label": {
                            "warning": "Предупреждение",
                            "no_data": "Часть данных отсутствует"
                            if r["rows_ingested"]
                            else "Нет данных",
                        }.get(kind, STATUS_LABELS_RU.get(r["status"], r["status"])),
                        "rows_ingested": r["rows_ingested"],
                        "finished_at": r["finished_at"],
                        "next_retry_at": (r.get("meta") or {}).get("next_retry_at"),
                        "reason": (r.get("meta") or {}).get("reason"),
                        "retry_attempts": (r.get("meta") or {}).get("retry_attempts"),
                        "max_retry_attempts": (r.get("meta") or {}).get("max_retry_attempts"),
                        "error_message": _humanize_sync_error(
                            r["message"], (r.get("meta") or {}).get("reason")
                        )
                        if r["status"] in {"failed", "rate_limited", "partial"}
                        else "",
                    }
                    for aid, r in per_acc_runs
                    for kind in [_ym_notice(r) if ym_report else ""]
                ]
            if marketplace == "ozon":
                ds_entry["status_only"] = False
                if per_acc_runs:
                    for acc in ds_entry["accounts"]:
                        acc["dataset"] = ds_key
                        acc["started_at"] = acc["finished_at"]
                        ozon_sync_status.enrich(acc, jobs.get(acc["account_id"], {}))
                    worst = max(
                        ds_entry["accounts"], key=lambda acc: self._STATUS_SEVERITY[acc["status"]]
                    )
                    ozon_sync_status.enrich(ds_entry, {})
                    ds_entry.update(status=worst["status"], status_label=worst["status_label"])
                    ds_entry["ozon_quota"] = worst.get("ozon_quota")
                    if any(acc["rows_ingested"] is None for acc in ds_entry["accounts"]):
                        ds_entry["rows_ingested"] = None
                else:
                    ozon_sync_status.enrich(ds_entry, next(iter(jobs.values()), {}))
            all_statuses.append(ds_entry["status"])
            if cfg["mandatory"]:
                mandatory_statuses.append(ds_entry["status"])
            datasets_out.append(ds_entry)

        incomplete = {"rate_limited", "partial", "failed"}
        # Never claim full coverage when no account-scoped Ozon record exists.
        if marketplace == "ozon":
            incomplete.add("not_run")
        incomplete_datasets = [d["label"] for d in datasets_out if d["status"] in incomplete]
        if any(s in {"rate_limited", "partial", "failed"} for s in all_statuses):
            overall = "partial"
            overall_label = "Обновлён частично (неполные данные)"
        elif any(
            s in {"queued", "running", "waiting_report", "waiting_quota"} for s in all_statuses
        ):
            overall = "running"
            overall_label = "Выполняется обновление"
        elif any(d.get("notice_kind") == "warning" for d in datasets_out):
            overall = "partial"
            overall_label = "Обновление завершено с предупреждением"
        elif all(s == "completed" for s in mandatory_statuses) and not incomplete_datasets:
            overall = "complete"
            overall_label = "Полностью обновлён"
        else:
            overall = "partial"
            overall_label = "Обновлён частично (неполные данные)"

        return {
            "marketplace": marketplace,
            "overall_status": overall,
            "overall_label": overall_label,
            "incomplete_datasets": incomplete_datasets,
            "datasets": datasets_out,
        }

    def status(self, marketplace: str = "ym", account_id: str | None = None) -> dict[str, Any]:
        if marketplace not in DATASETS_BY_MARKETPLACE:
            raise ValueError(f"Неподдерживаемый маркетплейс: {marketplace}")
        org_account_ids: set[str] = set()
        mp_accounts_map: dict[str, list[str]] = defaultdict(list)
        with contextlib.suppress(Exception):
            acc_rows = self._ch.query(
                "SELECT marketplace, account_id FROM dim_account FINAL"
                " WHERE organization_id = {oid:String}",
                parameters={"oid": self._org},
            ).result_rows
            for row in acc_rows:
                if len(row) >= 2:
                    mp_val, aid_val = str(row[0]), str(row[1])
                    org_account_ids.add(aid_val)
                    if aid_val not in mp_accounts_map[mp_val]:
                        mp_accounts_map[mp_val].append(aid_val)
                elif len(row) == 1:
                    org_account_ids.add(str(row[0]))

        runs_by_task: dict[str, dict[str, Any]] = {}
        runs_by_task_account: dict[tuple[str, str], dict[str, Any]] = {}
        last_success_by_task: dict[str, str] = {}
        org_mp_accounts: set[tuple[str, str]] = {
            (mp_k, aid_v) for mp_k, aids_v in mp_accounts_map.items() for aid_v in aids_v
        }
        from common.task_runs import (
            extract_meta_account_ids,
            parse_task_meta,
            run_matches_accounts,
            task_marketplace,
        )

        try:
            rows = self._ch.query(
                "SELECT task_name, run_id, status, started_at, finished_at, rows_ingested,"
                " message, meta_json"
                " FROM sys_task_runs"
                " WHERE startsWith(task_name, 'tasks.ym_collect.')"
                " OR startsWith(task_name, 'tasks.wb_collect.')"
                " OR startsWith(task_name, 'tasks.ozon_collect.')"
                " OR startsWith(task_name, 'tasks.transforms.')"
                " OR startsWith(task_name, 'tasks.marts.')"
                " ORDER BY finished_at DESC, started_at DESC, run_id DESC"
                " LIMIT 1 BY task_name, JSONExtractString(meta_json, 'organization_id'),"
                " JSONExtractString(meta_json, 'account_id'),"
                " JSONExtractRaw(meta_json, 'account_ids'),"
                " JSONExtractKeys(meta_json, 'accounts'), status"
            ).result_rows
            for tname, rid, st, st_at, fin_at, r_cnt, msg, meta_raw in rows:
                tname_s = str(tname)
                meta = parse_task_meta(meta_raw)
                meta_aids = extract_meta_account_ids(meta)
                t_mp = task_marketplace(tname_s)
                if t_mp == "ozon" and (
                    not org_mp_accounts or meta.get("organization_id") not in (None, "", self._org)
                ):
                    continue
                if org_mp_accounts:
                    if not run_matches_accounts(
                        tname_s,
                        meta,
                        org_mp_accounts,
                        account_id_filter=account_id,
                        allow_unscoped=(t_mp is None),
                    ):
                        continue
                else:
                    if meta_aids and not any(a in org_account_ids for a in meta_aids):
                        continue
                    if account_id and meta_aids and account_id not in meta_aids:
                        continue
                entry = {
                    "run_id": str(rid),
                    "status": _map_task_status(str(st)),
                    "started_at": str(st_at) if st_at else None,
                    "finished_at": str(fin_at) if fin_at else None,
                    "rows_ingested": int(meta.get("total_job_rows") or r_cnt or 0)
                    if t_mp == "ym"
                    else int(r_cnt or 0),
                    "message": _sanitize_error(str(msg or "")),
                    "meta": meta,
                }
                if tname_s in {
                    YM_DATASETS["finance"]["task"],
                    "tasks.ym_collect.ym_finance_recent",
                    YM_DATASETS["marketplace_services"]["task"],
                } and (
                    tname_s not in last_success_by_task
                    or any((tname_s, aid) not in runs_by_task_account for aid in meta_aids)
                ):
                    self._finance_status(
                        entry,
                        account_id,
                        services=tname_s == YM_DATASETS["marketplace_services"]["task"],
                    )
                if tname_s not in runs_by_task:
                    runs_by_task[tname_s] = entry
                for aid_key in meta_aids:
                    if (
                        aid_key in org_account_ids
                        and (tname_s, aid_key) not in runs_by_task_account
                    ):
                        runs_by_task_account[(tname_s, aid_key)] = entry
                if (
                    entry["status"] == "completed"
                    and tname_s not in last_success_by_task
                    and not (t_mp == "ym" and _ym_notice(entry) == "warning")
                ):
                    last_success_by_task[tname_s] = str(fin_at) if fin_at else ""
        except Exception:
            LOGGER.exception("sync_status_query_failed", organization_id=self._org)

        finance_empty_by_mp: dict[str, bool] = {}
        try:
            sales_pairs = {
                (str(r[0]), str(r[1]) if len(r) >= 2 else "")
                for r in self._ch.query(
                    "SELECT DISTINCT marketplace, account_id FROM stg_sales FINAL"
                    " WHERE day >= toDate(now(), 'Europe/Moscow') - 30"
                    " AND (marketplace, account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )",
                    parameters={"oid": self._org},
                ).result_rows
                if len(r) >= 1
            }
            fin_pairs = {
                (str(r[0]), str(r[1]) if len(r) >= 2 else "")
                for r in self._ch.query(
                    "SELECT DISTINCT marketplace, account_id FROM mrt_finance_daily FINAL"
                    " WHERE day >= toDate(now(), 'Europe/Moscow') - 30"
                    " AND (marketplace, account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )",
                    parameters={"oid": self._org},
                ).result_rows
                if len(r) >= 1
            }
            for mp_code in DATASETS_BY_MARKETPLACE:
                if account_id and mp_code == marketplace:
                    finance_empty_by_mp[mp_code] = (mp_code, account_id) in sales_pairs and (
                        mp_code,
                        account_id,
                    ) not in fin_pairs
                else:
                    mp_sales_aids = {a for m, a in sales_pairs if m == mp_code}
                    mp_fin_aids = {a for m, a in fin_pairs if m == mp_code}
                    finance_empty_by_mp[mp_code] = bool(mp_sales_aids - mp_fin_aids)
        except Exception:
            pass

        selected_status = self._build_marketplace_status(
            marketplace,
            runs_by_task,
            last_success_by_task,
            finance_empty_with_orders=finance_empty_by_mp.get(marketplace, False),
            runs_by_task_account=runs_by_task_account,
            mp_accounts=mp_accounts_map.get(marketplace, []),
            account_id=account_id,
        )
        selected_status["accounts"] = mp_accounts_map.get(marketplace, [])
        if marketplace == "ym":
            accounts = selected_status["accounts"]
            quotas = (
                self._ym_quotas(account_id)
                if accounts and (not account_id or account_id in accounts)
                else {}
            )
            for dataset in selected_status["datasets"]:
                dataset["quota"] = quotas.get(dataset["dataset"])
        summary = {}
        for mp_code in DATASETS_BY_MARKETPLACE:
            mp_res = (
                selected_status
                if mp_code == marketplace
                else self._build_marketplace_status(
                    mp_code,
                    runs_by_task,
                    last_success_by_task,
                    finance_empty_with_orders=finance_empty_by_mp.get(mp_code, False),
                    runs_by_task_account=runs_by_task_account,
                    mp_accounts=mp_accounts_map.get(mp_code, []),
                )
            )
            summary[mp_code] = {
                "overall_status": mp_res["overall_status"],
                "overall_label": mp_res["overall_label"],
            }
        selected_status["marketplaces_summary"] = summary
        return selected_status

    def _active_marketplaces(self) -> list[str]:
        try:
            rows = self._ch.query(
                "SELECT marketplace, account_id FROM dim_account FINAL"
                " WHERE organization_id = {oid:String}",
                parameters={"oid": self._org},
            ).result_rows
            raw_accounts = [(str(r[0]), str(r[1])) for r in rows]
            active_accounts = filter_active_accounts(self._ch, raw_accounts, self._org)
            mps = list(
                dict.fromkeys(mp for mp, _ in active_accounts if mp in DATASETS_BY_MARKETPLACE)
            )
            if mps:
                return mps
        except Exception:
            pass
        return ["ym", "wb", "ozon"]

    def _enqueue_ym_report(
        self,
        celery: Any,
        lock_key: str,
        dataset: str,
        kwargs: dict[str, Any],
        business: str | None,
    ) -> dict[str, Any]:
        cfg = YM_DATASETS[dataset]
        result = {
            "marketplace": "ym",
            "dataset": dataset,
            "label": cfg["label"],
            "status": "failed",
            "run_id": None,
            "deduplicated": False,
            "message": "Очередь недоступна. Постановка не подтверждена.",
        }
        redis = self._redis
        if redis is None:
            return result
        run_id = str(uuid.uuid4())
        pending = "sending:" + run_id
        try:
            reserved = redis.set(lock_key, pending, nx=True, ex=30)
            if not reserved:
                existing = redis.get(lock_key)
                if isinstance(existing, bytes):
                    existing = existing.decode()
                if not existing or existing.startswith("sending:"):
                    result["message"] = "Постановка предыдущей задачи ещё не подтверждена."
                    return result
                run_id = str(existing)
        except Exception:
            return result
        if reserved:
            try:
                celery.send_task(cfg["task"], kwargs=kwargs, task_id=run_id)
            except Exception:
                with contextlib.suppress(Exception):
                    redis.eval(
                        "if redis.call('GET',KEYS[1]) == ARGV[1] then "
                        "return redis.call('DEL',KEYS[1]) end return 0",
                        1,
                        lock_key,
                        pending,
                    )
                result["message"] = "Брокер задач не подтвердил постановку в очередь."
                return result
            with contextlib.suppress(Exception):
                redis.set(lock_key, run_id, ex=600)
        quota = self._business_quotas(business, dataset).get(dataset)
        result.update(
            status="queued",
            run_id=run_id,
            deduplicated=not reserved,
            message="В очереди" if reserved else "Задача уже выполняется или находится в очереди.",
            next_retry_at=quota.get("next_allowed_at") if quota and quota.get("reason") else None,
        )
        return result

    def run_sync(
        self,
        *,
        marketplace: str,
        account_id: str | None = None,
        datasets: list[str],
        date_from: date | None = None,
        date_to: date | None = None,
        days: int = 30,
    ) -> dict[str, Any]:
        if marketplace != "all" and marketplace not in DATASETS_BY_MARKETPLACE:
            raise ValueError(
                f"Неподдерживаемый маркетплейс для ручной синхронизации: {marketplace}"
            )
        target_mps = self._active_marketplaces() if marketplace == "all" else [marketplace]
        from common.dates_msk import moscow_today

        today = moscow_today()
        if date_from and date_to and date_to >= date_from:
            resolved_days = max(
                1,
                min(max((today - date_from).days + 1, (date_to - date_from).days + 1), 365),
            )
        elif date_from:
            resolved_days = max(1, min((today - date_from).days + 1, 365))
        else:
            resolved_days = max(1, min(days, 365))

        celery = get_producer(self._settings)
        results: list[dict[str, Any]] = []
        any_new_queued = False
        any_backfill_selected = False

        for mp_code in target_mps:
            catalog = DATASETS_BY_MARKETPLACE[mp_code]
            selected = [d for d in datasets if d in catalog]
            if not datasets:
                selected = list(catalog.keys())
            business = (
                self._ym_business(account_id)
                if mp_code == "ym" and YM_REPORT_TYPES.keys() & set(selected)
                else None
            )

            for ds in selected:
                cfg = catalog[ds]
                if cfg["backfill"]:
                    any_backfill_selected = True
                lock_key = (
                    f"sync:run:{self._org}:{mp_code}:{account_id or 'all'}:{ds}:{resolved_days}"
                )
                task_kwargs: dict[str, Any] = {"days": resolved_days} if cfg["backfill"] else {}
                if account_id:
                    task_kwargs["account_id"] = account_id
                if cfg["backfill"] and date_from is not None:
                    task_kwargs["date_from"] = date_from.isoformat()
                if cfg["backfill"] and date_to is not None:
                    task_kwargs["date_to"] = date_to.isoformat()
                if mp_code == "ym" and ds in YM_REPORT_TYPES:
                    if account_id and not business:
                        results.append(
                            {
                                "marketplace": mp_code,
                                "dataset": ds,
                                "label": cfg["label"],
                                "status": "failed",
                                "run_id": None,
                                "deduplicated": False,
                                "message": "Не подтверждён доступ к кабинету Яндекс Маркета.",
                            }
                        )
                        continue
                    if date_from or date_to:
                        lock_key += f":{date_from}:{date_to}"
                    results.append(
                        self._enqueue_ym_report(celery, lock_key, ds, task_kwargs, business)
                    )
                    continue
                if mp_code == "ozon" and cfg["backfill"]:
                    lock_key += f":{date_from}:{date_to}"
                existing_run_id = None
                if self._redis is not None:
                    try:
                        raw_val = self._redis.get(lock_key)
                        if raw_val:
                            existing_run_id = (
                                raw_val.decode("utf-8")
                                if isinstance(raw_val, bytes)
                                else str(raw_val)
                            )
                    except Exception:
                        existing_run_id = None

                if existing_run_id:
                    results.append(
                        {
                            "marketplace": mp_code,
                            "dataset": ds,
                            "label": cfg["label"],
                            "status": "queued",
                            "run_id": existing_run_id,
                            "deduplicated": True,
                            "message": "Задача уже выполняется или находится в очереди.",
                        }
                    )
                    continue

                run_id = str(uuid.uuid4())
                if self._redis is not None:
                    with contextlib.suppress(Exception):
                        self._redis.set(lock_key, run_id, nx=True, ex=600)
                if mp_code == "ozon":
                    celery.send_task(
                        cfg["task"],
                        kwargs=task_kwargs,
                        task_id=run_id,
                        headers={"ozon_priority": "manual"},
                    )
                else:
                    celery.send_task(cfg["task"], kwargs=task_kwargs, task_id=run_id)
                for extra_task in cfg.get("extra_tasks") or []:
                    celery.send_task(extra_task, kwargs=task_kwargs)
                any_new_queued = True
                results.append(
                    {
                        "marketplace": mp_code,
                        "dataset": ds,
                        "label": cfg["label"],
                        "status": "queued",
                        "run_id": run_id,
                        "deduplicated": False,
                        "message": "Задача поставлена в очередь.",
                    }
                )

        if any_new_queued and not any_backfill_selected:
            celery.send_task(
                "tasks.transforms.transform_backfill_days",
                kwargs={"days": resolved_days},
                countdown=5,
            )
            celery.send_task(
                "tasks.marts.build_marts_backfill_days",
                kwargs={"days": resolved_days},
                countdown=10,
            )

        return {
            "marketplace": marketplace,
            "days": resolved_days,
            "runs": results,
        }

    def get_settings(self, marketplace: str = "ym") -> list[dict[str, Any]]:
        if marketplace not in DATASETS_BY_MARKETPLACE:
            raise ValueError(f"Неподдерживаемый маркетплейс: {marketplace}")
        catalog = DATASETS_BY_MARKETPLACE[marketplace]
        saved: dict[str, dict[str, Any]] = {}
        try:
            rows = self._ch.query(
                "SELECT dataset, enabled, interval_minutes, history_days, overlap_days, updated_at"
                " FROM sys_sync_settings FINAL"
                " WHERE organization_id = {oid:String} AND marketplace = {mp:String}",
                parameters={"oid": self._org, "mp": marketplace},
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
            LOGGER.debug(
                "sync_settings_read_fallback",
                organization_id=self._org,
                marketplace=marketplace,
            )

        return [
            {
                "marketplace": marketplace,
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
            for ds, cfg in catalog.items()
        ]

    def update_settings(
        self, items: list[dict[str, Any]], marketplace: str = "ym"
    ) -> list[dict[str, Any]]:
        if marketplace not in DATASETS_BY_MARKETPLACE:
            raise ValueError(f"Неподдерживаемый маркетплейс: {marketplace}")
        now = datetime.now(UTC).replace(tzinfo=None)
        for item in items:
            item_mp = str(item.get("marketplace") or marketplace)
            if item_mp not in DATASETS_BY_MARKETPLACE:
                continue
            ds = str(item.get("dataset") or "")
            if ds not in DATASETS_BY_MARKETPLACE[item_mp]:
                continue
            enabled = 1 if item.get("enabled", True) else 0
            interval = max(15, min(int(item.get("interval_minutes", 60)), 1440))
            history = max(1, min(int(item.get("history_days", 30)), 365))
            overlap = max(0, min(int(item.get("overlap_days", 3)), 30))
            self._ch.command(
                "INSERT INTO sys_sync_settings"
                " (organization_id, marketplace, dataset, enabled, interval_minutes,"
                " history_days, overlap_days, updated_at)"
                " VALUES ({oid:String}, {mp:String}, {ds:String}, {en:UInt8}, {iv:UInt32},"
                " {hd:UInt16}, {od:UInt16}, {ts:DateTime})",
                parameters={
                    "oid": self._org,
                    "mp": item_mp,
                    "ds": ds,
                    "en": enabled,
                    "iv": interval,
                    "hd": history,
                    "od": overlap,
                    "ts": now,
                },
            )
        return self.get_settings(marketplace=marketplace)
