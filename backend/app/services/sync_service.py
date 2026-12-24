"""Manual and scheduled dataset synchronization management service."""

from __future__ import annotations

import contextlib
import math
import os
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Any

import structlog
from app.core.config import Settings
from app.services.task_queue import get_producer
from app.services.tenancy import filter_active_accounts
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

    def _ym_quotas(self, account_id: str | None) -> dict[str, dict[str, int | None]]:
        """Read existing generation deadlines. Never reserve a slot or contact Market."""
        from app.services.marketplace_credentials import connections

        try:
            conn = connections(self._ch, self._settings)["ym"]
            if not conn.account_ids or not conn.permits(
                account_id or conn.account_ids[0], self._org
            ):
                return {}
            business = conn.value("YM_BUSINESS_ID")
            if not business or not business.isdigit():
                return {}
            tier = os.getenv("YM_TARIFF_TIER") or os.getenv("YM_SUBSCRIPTION_TIER") or ""
            medium = tier.strip().lower() in {"medium", "медиум", "ym_medium"}
            finance_gap = 60 if medium else 120
            scope = f"{self._org}:{business}"
            reports = {
                "finance": ("united-netting", scope, finance_gap),
                "marketplace_services": ("united-marketplace-services", scope, finance_gap),
                "funnel": ("shows-sales", business, 360 if medium else 600),
            }
            result: dict[str, dict[str, int | None]] = {
                ds: {"interval_seconds": gap, "wait_seconds": None}
                for ds, (_, _, gap) in reports.items()
            }
            if self._redis is None:
                return result
            # A missing key cannot distinguish an idle worker from a worker
            # that has never reported its quota. Only positive evidence is shown.
            try:
                values = self._redis.mget(
                    [f"quota:ym:{kind}:scope:{owner}" for kind, owner, _ in reports.values()]
                )
            except Exception:
                LOGGER.warning("ym_quota_read_failed")
                return result
            now = datetime.now(UTC).timestamp()
            for ds, value in zip(reports, values, strict=True):
                if value is None:
                    continue
                with contextlib.suppress(ValueError, TypeError, OverflowError):
                    result[ds]["wait_seconds"] = max(0, math.ceil(float(value) - now))
            return result
        except Exception:
            LOGGER.warning("ym_quota_scope_unavailable")
            return {}

    _STATUS_SEVERITY: MappingProxyType[str, int] = MappingProxyType(
        {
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
            if len(accounts_list) > 1 and not account_id:
                for aid in accounts_list:
                    acc_latest = next(
                        (by_acc_map[(c, aid)] for c in candidates if (c, aid) in by_acc_map),
                        None,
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

            latest = next((runs_by_task[c] for c in candidates if c in runs_by_task), None)
            last_ok = next(
                (last_success_by_task[c] for c in candidates if last_success_by_task.get(c)),
                None,
            )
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
            ):
                st = "partial"
                st_label = "неполные данные (0 строк)"
                err_msg = (
                    "Финансовый отчёт вернул 0 строк за период, в котором есть заказы/продажи."
                )
            all_statuses.append(st)
            if cfg["mandatory"]:
                mandatory_statuses.append(st)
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
            if per_acc_runs:
                ds_entry["accounts"] = [
                    {
                        "account_id": aid,
                        "status": r["status"],
                        "status_label": STATUS_LABELS_RU.get(r["status"], r["status"]),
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
                ]
            datasets_out.append(ds_entry)

        incomplete_datasets = [
            d["label"] for d in datasets_out if d["status"] in {"rate_limited", "partial", "failed"}
        ]
        if any(s in {"rate_limited", "partial", "failed"} for s in all_statuses):
            overall = "partial"
            overall_label = "Обновлён частично (неполные данные)"
        elif any(s in {"queued", "running"} for s in all_statuses):
            overall = "running"
            overall_label = "Выполняется обновление"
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
                " ORDER BY finished_at DESC LIMIT 300"
            ).result_rows
            for tname, rid, st, st_at, fin_at, r_cnt, msg, meta_raw in rows:
                tname_s = str(tname)
                meta = parse_task_meta(meta_raw)
                meta_aids = extract_meta_account_ids(meta)
                t_mp = task_marketplace(tname_s)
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
                    "rows_ingested": int(r_cnt or 0),
                    "message": _sanitize_error(str(msg or "")),
                    "meta": meta,
                }
                if tname_s not in runs_by_task:
                    runs_by_task[tname_s] = entry
                for aid_key in meta_aids:
                    if (
                        aid_key in org_account_ids
                        and (tname_s, aid_key) not in runs_by_task_account
                    ):
                        runs_by_task_account[(tname_s, aid_key)] = entry
                if str(st) in {"success", "completed"} and tname_s not in last_success_by_task:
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
            if not selected:
                selected = list(catalog.keys())

            for ds in selected:
                cfg = catalog[ds]
                if cfg["backfill"]:
                    any_backfill_selected = True
                lock_key = (
                    f"sync:run:{self._org}:{mp_code}:{account_id or 'all'}:{ds}:{resolved_days}"
                )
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

                task_kwargs: dict[str, Any] = {"days": resolved_days} if cfg["backfill"] else {}
                if account_id:
                    task_kwargs["account_id"] = account_id
                if cfg["backfill"] and date_from is not None:
                    task_kwargs["date_from"] = date_from.isoformat()
                if cfg["backfill"] and date_to is not None:
                    task_kwargs["date_to"] = date_to.isoformat()
                run_id = str(uuid.uuid4())
                if self._redis is not None:
                    with contextlib.suppress(Exception):
                        self._redis.set(lock_key, run_id, nx=True, ex=600)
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
