"""WB collection tasks."""

from __future__ import annotations

import contextlib
import json
import logging
import os
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.chunking import date_chunks
from app.utils.collection import (
    collect_incremental,
    collect_snapshot,
    insert_rows,
    wrap_task,
)
from app.utils.locking import LockNotAcquiredError, lock_scope
from app.utils.metrics import observe_empty_payload
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context
from app.utils.sync_control import (
    ensure_marketplace_account_registered,
    get_dataset_sync_settings,
    handle_collector_rate_limit,
    parse_optional_date,
    reset_rate_limit_budget,
    trigger_post_backfill_rebuild,
)
from app.utils.watermarks import set_watermark

from collectors.wb import endpoints
from collectors.wb.client import WbApiClient
from collectors.wb.parsers import (
    parse_funnel,
    parse_orders,
    parse_sales,
    parse_sales_report_lines,
    parse_stocks,
    parse_warehouses,
    parse_wb_ad_clusters,
    parse_wb_ads_daily,
    parse_wb_campaigns,
)
from common.bidder_clusters import classify_maturity_tier
from common.dates_msk import moscow_today
from common.finance import FINANCE_CATEGORIES

LOGGER = logging.getLogger(__name__)

WB_ACCOUNT_ID = os.getenv("WB_ACCOUNT_ID", "default")
MOSCOW_TZ = ZoneInfo("Europe/Moscow")
# realization lines of past days are corrected for a few days after the report
SALES_REPORT_LOOKBACK_DAYS = 7

RAW_WB_SALES_REPORT_COLUMNS = [
    "run_id",
    "account_id",
    "rrd_id",
    "report_id",
    "report_type",
    "day",
    "nm_id",
    "doc_type",
    "oper_name",
    "quantity",
    *FINANCE_CATEGORIES,
    "net_accrued",
    "payload",
]

RAW_MARKETPLACE_BALANCE_COLUMNS = [
    "run_id",
    "marketplace",
    "account_id",
    "snapshot_ts",
    "balance",
    "for_withdraw",
    "payload",
]

RAW_WB_SALES_COLUMNS = [
    "run_id",
    "account_id",
    "srid",
    "sale_id",
    "last_change_ts",
    "event_ts",
    "nm_id",
    "chrt_id",
    "barcode",
    "quantity",
    "price_rub",
    "payout_rub",
    "is_return",
    "payload",
]

RAW_WB_ORDERS_COLUMNS = [
    "run_id",
    "account_id",
    "srid",
    "last_change_ts",
    "event_ts",
    "nm_id",
    "chrt_id",
    "quantity",
    "price_rub",
    "payload",
]

RAW_WB_STOCKS_COLUMNS = [
    "run_id",
    "account_id",
    "snapshot_ts",
    "nm_id",
    "chrt_id",
    "sku",
    "warehouse_id",
    "amount",
    "payload",
    "fulfillment_model",
]

RAW_WB_WAREHOUSES_COLUMNS = [
    "run_id",
    "account_id",
    "warehouse_id",
    "office_id",
    "name",
    "delivery_type",
    "fulfillment_model",
    "is_deleting",
    "is_processing",
    "snapshot_ts",
    "payload",
]

RAW_WB_FUNNEL_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    "nm_id",
    "open_card_count",
    "add_to_cart_count",
    "orders_count",
    "orders_sum_rub",
    "buyouts_count",
    "buyouts_sum_rub",
    "cancel_count",
    "cancel_sum_rub",
    "add_to_cart_conv",
    "cart_to_order_conv",
    "buyout_percent",
    "add_to_wishlist",
    "currency",
    "payload",
]


def _wb_client(capability: str) -> WbApiClient | None:
    statistics_token = credentials.value("WB_TOKEN_STATISTICS")
    analytics_token = credentials.value("WB_TOKEN_ANALYTICS")
    finance_token = credentials.value("WB_TOKEN_FINANCE")
    promotion_token = credentials.value("WB_TOKEN_PROMOTION")
    marketplace_token = credentials.value("WB_TOKEN_MARKETPLACE")
    required_token = {
        "statistics": statistics_token,
        "analytics": analytics_token,
        "finance": finance_token or statistics_token,
        "promotion": promotion_token,
    }[capability]
    if not required_token:
        return None
    return WbApiClient(
        statistics_token=statistics_token,
        analytics_token=analytics_token,
        finance_token=finance_token,
        promotion_token=promotion_token,
        marketplace_token=marketplace_token,
    )


# -- Sales tasks --


def _run_wb_daily_backfill(
    *,
    task_name: str,
    source: str,
    table: str,
    columns: list[str],
    account_id: str,
    days: int,
    date_from: str | None,
    date_to: str | None,
    fetch_day_fn: Any,
    parse_fn: Any,
) -> dict[str, Any]:
    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    redis_client = get_redis_client()
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    today = moscow_today()
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    end_day = parsed_to or today
    if parsed_from is not None:
        start_day = min(parsed_from, end_day)
    else:
        safe_days = max(1, min(days, 90))
        start_day = end_day - timedelta(days=safe_days - 1)

    total_rows = 0
    completed_from: date | None = None
    completed_to: date | None = None
    try:
        with lock_scope(
            redis_client=redis_client,
            source=source,
            account_id=account_id,
            ttl_seconds=1200,
            auto_renew=True,
        ) as lock:
            day_cursor = start_day
            while day_cursor <= end_day:
                lock.ensure_held()
                records = fetch_day_fn(day_cursor)
                rows = parse_fn(records, run_id=run_id, account_id=account_id)
                if not rows:
                    observe_empty_payload(source)
                total_rows += insert_rows(ch_client, table, columns, rows)
                if completed_from is None:
                    completed_from = day_cursor
                completed_to = day_cursor
                day_cursor += timedelta(days=1)

            reset_rate_limit_budget(
                redis_client, marketplace="wb", source=source, account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                total_rows,
                f"{source} backfill {start_day.isoformat()}..{end_day.isoformat()}",
                meta={"account_id": account_id, "source": source},
            )
            trigger_post_backfill_rebuild(
                max(1, (end_day - start_day).days + 1),
                redis_client,
                start_day=start_day,
            )
            return {
                "status": "success",
                "rows": total_rows,
                "from_day": start_day.isoformat(),
                "to_day": end_day.isoformat(),
            }
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="wb",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source=source,
                account_id=account_id,
                total_inserted=total_rows,
                completed_from=completed_from,
                completed_to=completed_to,
                requested_from=start_day,
                requested_to=end_day,
                watermark=False,
                retry_kwargs={"account_id": account_id},
                backfill_days=days,
            )
        log_task_run(ch_client, task_name, run_id, started_at, "failed", total_rows, str(exc))
        raise
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", total_rows, str(exc))
        raise


@shared_task(name="tasks.wb_collect.wb_sales_incremental")
@credentials.marketplace_task("wb")
def wb_sales_incremental(account_id: str = WB_ACCOUNT_ID) -> dict[str, Any]:
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(ch_client, "wb", "orders")
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    wb = _wb_client("statistics")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    overlap = timedelta(days=cfg["overlap_days"])

    def fetch(watermark: datetime) -> list[dict[str, Any]]:
        return wb.sales_since(watermark - overlap)

    return wrap_task(
        collect_incremental,
        task_name="tasks.wb_collect.wb_sales_incremental",
        source="wb_sales",
        account_id=account_id,
        fetch_fn=fetch,
        parse_fn=parse_sales,
        columns=RAW_WB_SALES_COLUMNS,
        table="raw_wb_sales",
    )


@shared_task(name="tasks.wb_collect.wb_sales_backfill_days")
@credentials.marketplace_task("wb")
def wb_sales_backfill_days(
    days: int = 14,
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    wb = _wb_client("statistics")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    return _run_wb_daily_backfill(
        task_name="tasks.wb_collect.wb_sales_backfill_days",
        source="wb_sales",
        table="raw_wb_sales",
        columns=RAW_WB_SALES_COLUMNS,
        account_id=account_id,
        days=days,
        date_from=date_from,
        date_to=date_to,
        fetch_day_fn=wb.sales_for_day,
        parse_fn=parse_sales,
    )


# -- Orders tasks --


@shared_task(name="tasks.wb_collect.wb_orders_incremental")
@credentials.marketplace_task("wb")
def wb_orders_incremental(account_id: str = WB_ACCOUNT_ID) -> dict[str, Any]:
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(ch_client, "wb", "orders")
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    wb = _wb_client("statistics")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    overlap = timedelta(days=cfg["overlap_days"])

    def fetch(watermark: datetime) -> list[dict[str, Any]]:
        return wb.orders_since(watermark - overlap)

    return wrap_task(
        collect_incremental,
        task_name="tasks.wb_collect.wb_orders_incremental",
        source="wb_orders",
        account_id=account_id,
        fetch_fn=fetch,
        parse_fn=parse_orders,
        columns=RAW_WB_ORDERS_COLUMNS,
        table="raw_wb_orders",
    )


@shared_task(name="tasks.wb_collect.wb_orders_backfill_days")
@credentials.marketplace_task("wb")
def wb_orders_backfill_days(
    days: int = 14,
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    wb = _wb_client("statistics")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    return _run_wb_daily_backfill(
        task_name="tasks.wb_collect.wb_orders_backfill_days",
        source="wb_orders",
        table="raw_wb_orders",
        columns=RAW_WB_ORDERS_COLUMNS,
        account_id=account_id,
        days=days,
        date_from=date_from,
        date_to=date_to,
        fetch_day_fn=wb.orders_for_day,
        parse_fn=parse_orders,
    )


# -- Stocks tasks --


def _load_wb_chrt_to_nm(ch_client: Any, account_id: str) -> dict[int, int]:
    """Load ``chrt_id -> nm_id`` mapping from raw_wb_stocks, dim_product, and catalog heads."""
    mapping: dict[int, int] = {}
    queries = (
        (
            "raw_wb_stocks",
            "SELECT chrt_id, any(nm_id) FROM raw_wb_stocks FINAL "
            "WHERE account_id = {aid:String} AND chrt_id > 0 AND nm_id IS NOT NULL "
            "GROUP BY chrt_id",
        ),
        (
            "dim_product",
            "SELECT chrt_id, any(nm_id) FROM dim_product FINAL "
            "WHERE marketplace = 'wb' AND account_id = {aid:String} "
            "AND chrt_id IS NOT NULL AND chrt_id > 0 AND nm_id IS NOT NULL "
            "GROUP BY chrt_id",
        ),
        (
            "hist_objects",
            "SELECT JSONExtractUInt(size, 'chrtID') AS chrt_id, "
            "any(JSONExtractUInt(o.body, 'card', 'nmID')) AS nm_id "
            "FROM hist_refs AS r FINAL "
            "INNER JOIN hist_objects AS o FINAL ON o.object_hash = r.head_object "
            "ARRAY JOIN JSONExtractArrayRaw(o.body, 'card', 'sizes') AS size "
            "WHERE r.marketplace = 'wb' AND r.account_id = {aid:String} "
            "AND r.repo = 'product' AND r.is_deleted = 0 "
            "AND JSONExtractUInt(o.body, 'card', 'nmID') > 0 "
            "AND JSONExtractUInt(size, 'chrtID') > 0 "
            "GROUP BY chrt_id",
        ),
    )
    for source_name, sql in queries:
        try:
            rows = ch_client.query(sql, parameters={"aid": account_id}).result_rows
            for chrt_id, nm_id in rows:
                if chrt_id and nm_id and int(chrt_id) not in mapping:
                    mapping[int(chrt_id)] = int(nm_id)
        except Exception as exc:
            LOGGER.warning(
                "wb_chrt_to_nm_lookup_failed source=%s account_id=%s error=%s",
                source_name,
                account_id,
                exc,
            )
    return mapping


@shared_task(name="tasks.wb_collect.wb_stocks_snapshot")
@credentials.marketplace_task("wb")
def wb_stocks_snapshot(account_id: str = WB_ACCOUNT_ID) -> dict[str, Any]:
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(ch_client, "wb", "stocks")
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    wb = _wb_client("analytics")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    def fetch() -> list[dict[str, Any]]:
        wh_info_by_id: dict[int, dict[str, Any]] = {}
        wh_rows: list[dict[str, Any]] = []
        if getattr(wb, "marketplace_token", ""):
            wh_records = wb.marketplace_warehouses()
            if wh_records:
                wh_run_id, wh_snap = new_run_context()
                wh_rows = parse_warehouses(wh_records, wh_run_id, account_id, wh_snap)
                if wh_rows:
                    insert_rows(ch_client, "raw_wb_warehouses", RAW_WB_WAREHOUSES_COLUMNS, wh_rows)
                    wh_info_by_id = {int(r["warehouse_id"]): r for r in wh_rows}

        fbw_records: list[dict[str, Any]] = []
        for item in wb.stocks():
            if not isinstance(item, dict):
                continue
            row = {**item, "fulfillment_model": "FBW"}
            if row.get("warehouseId") == -999999 and not row.get("warehouseName"):
                row["warehouseName"] = "Склад WB"
            fbw_records.append(row)

        fbs_records: list[dict[str, Any]] = []
        seller_fn = getattr(wb, "seller_warehouses_stocks", None)
        if callable(seller_fn):
            try:
                for item in seller_fn():
                    if not isinstance(item, dict):
                        continue
                    try:
                        wh_id = int(item.get("warehouseId") or 0)
                    except TypeError, ValueError:
                        wh_id = 0
                    wh_meta = wh_info_by_id.get(wh_id, {})
                    row = {
                        **item,
                        "fulfillment_model": wh_meta.get("fulfillment_model") or "FBS",
                    }
                    if not row.get("warehouseName") and wh_meta.get("name"):
                        row["warehouseName"] = wh_meta["name"]
                    fbs_records.append(row)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (401, 403):
                    raise
                if getattr(wb, "marketplace_token", "") and wh_rows:
                    chrt_to_nm = _load_wb_chrt_to_nm(ch_client, account_id)
                    chrt_ids = list(chrt_to_nm.keys())
                    if chrt_ids:
                        for wh_meta in wh_rows:
                            if wh_meta.get("is_deleting"):
                                continue
                            wh_id = int(wh_meta["warehouse_id"])
                            for item in wb.marketplace_warehouse_stocks(wh_id, chrt_ids):
                                chrt_id = int(item.get("chrtId") or 0)
                                row = {
                                    **item,
                                    "warehouseId": wh_id,
                                    "warehouseName": wh_meta.get("name") or "",
                                    "fulfillment_model": wh_meta.get("fulfillment_model") or "FBS",
                                }
                                if chrt_id in chrt_to_nm and not row.get("nmId"):
                                    row["nmId"] = chrt_to_nm[chrt_id]
                                fbs_records.append(row)
                    else:
                        LOGGER.warning(
                            "wb_fbs_stocks_unavailable account_id=%s status=%s reason=no_chrt_ids",
                            account_id,
                            exc.response.status_code,
                        )
                else:
                    LOGGER.warning(
                        "wb_fbs_stocks_unavailable account_id=%s status=%s",
                        account_id,
                        exc.response.status_code,
                    )

        return fbw_records + fbs_records

    return collect_snapshot(
        task_name="tasks.wb_collect.wb_stocks_snapshot",
        source="wb_stocks",
        account_id=account_id,
        fetch_fn=fetch,
        parse_fn=parse_stocks,
        columns=RAW_WB_STOCKS_COLUMNS,
        table="raw_wb_stocks",
    )


# -- Funnel tasks --


@shared_task(name="tasks.wb_collect.wb_funnel_roll")
@credentials.marketplace_task("wb")
def wb_funnel_roll(
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    task_name = "tasks.wb_collect.wb_funnel_roll"
    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(ch_client, "wb", "funnel")
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    wb = _wb_client("analytics")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    to_day = parsed_to or moscow_today()
    from_day = (
        min(parsed_from, to_day)
        if parsed_from is not None
        else to_day - timedelta(days=max(7, cfg["overlap_days"]))
    )

    redis_client = get_redis_client()
    inserted = 0
    completed_from: date | None = None
    completed_to: date | None = None
    try:
        with lock_scope(
            redis_client=redis_client,
            source="wb_funnel",
            account_id=account_id,
            ttl_seconds=1200,
            auto_renew=True,
        ) as lock:
            for chunk_from, chunk_to in date_chunks(from_day, to_day, chunk_days=3):
                lock.ensure_held()
                records = wb.funnel_daily(from_day=chunk_from, to_day=chunk_to)
                rows = parse_funnel(records, run_id=run_id, account_id=account_id)
                if not rows:
                    observe_empty_payload("wb_funnel")
                inserted += insert_rows(
                    ch_client,
                    "raw_wb_funnel_daily",
                    RAW_WB_FUNNEL_COLUMNS,
                    rows,
                )
                if completed_from is None:
                    completed_from = chunk_from
                completed_to = chunk_to
            reset_rate_limit_budget(
                redis_client, marketplace="wb", source="wb_funnel", account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "wb funnel hourly roll",
                meta={"account_id": account_id, "source": "wb_funnel"},
            )
            return {"status": "success", "rows": inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="wb",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source="wb_funnel",
                account_id=account_id,
                total_inserted=inserted,
                completed_from=completed_from,
                completed_to=completed_to,
                requested_from=from_day,
                requested_to=to_day,
                watermark=False,
                retry_kwargs={"account_id": account_id},
            )
        log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
        raise
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
        raise


@shared_task(name="tasks.wb_collect.wb_funnel_backfill_days")
@credentials.marketplace_task("wb")
def wb_funnel_backfill_days(
    days: int = 14,
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    task_name = "tasks.wb_collect.wb_funnel_backfill_days"
    run_id, started_at = new_run_context()
    wb = _wb_client("analytics")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    ch_client = get_ch_client()
    redis_client = get_redis_client()
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    now_day = moscow_today()
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    end_day = parsed_to or now_day
    if parsed_from is not None:
        start_day = min(parsed_from, end_day)
        safe_days = max(1, (end_day - start_day).days + 1)
    else:
        safe_days = max(1, min(days, 364))
        start_day = end_day - timedelta(days=safe_days)

    total_rows = 0
    completed_from: date | None = None
    completed_to: date | None = None
    try:
        with lock_scope(
            redis_client=redis_client,
            source="wb_funnel",
            account_id=account_id,
            ttl_seconds=1200,
            auto_renew=True,
        ) as lock:
            for chunk_from, chunk_to in date_chunks(start_day, end_day, chunk_days=3):
                lock.ensure_held()
                records = wb.funnel_daily(from_day=chunk_from, to_day=chunk_to)
                rows = parse_funnel(records, run_id=run_id, account_id=account_id)
                if not rows:
                    observe_empty_payload("wb_funnel")
                total_rows += insert_rows(
                    ch_client,
                    "raw_wb_funnel_daily",
                    RAW_WB_FUNNEL_COLUMNS,
                    rows,
                )
                if completed_from is None:
                    completed_from = chunk_from
                completed_to = chunk_to

            reset_rate_limit_budget(
                redis_client, marketplace="wb", source="wb_funnel", account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                total_rows,
                f"wb funnel backfill {safe_days} days",
                meta={"account_id": account_id, "source": "wb_funnel"},
            )
            trigger_post_backfill_rebuild(safe_days, redis_client, start_day=start_day)
            return {"status": "success", "rows": total_rows, "days": safe_days}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="wb",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source="wb_funnel",
                account_id=account_id,
                total_inserted=total_rows,
                completed_from=completed_from,
                completed_to=completed_to,
                requested_from=start_day,
                requested_to=end_day,
                watermark=False,
                retry_kwargs={"account_id": account_id},
                backfill_days=days,
            )
        log_task_run(ch_client, task_name, run_id, started_at, "failed", total_rows, str(exc))
        raise
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", total_rows, str(exc))
        raise


# -- Finance tasks --


def _moscow_today() -> date:
    return datetime.now(MOSCOW_TZ).date()


def _wb_account_has_orders_or_sales(
    ch_client: Any,
    account_id: str,
    start_day: date,
    end_day: date,
) -> bool:
    if ch_client is None or not account_id or not hasattr(ch_client, "query"):
        return False
    params = {"aid": account_id, "d1": start_day, "d2": end_day}
    with contextlib.suppress(Exception):
        rows = ch_client.query(
            "SELECT count() FROM stg_sales"
            " WHERE marketplace = 'wb' AND account_id = {aid:String}"
            " AND day BETWEEN {d1:Date} AND {d2:Date}",
            parameters=params,
        ).result_rows
        if rows and int(rows[0][0] or 0) > 0:
            return True
    with contextlib.suppress(Exception):
        rows = ch_client.query(
            "SELECT count() FROM raw_wb_orders"
            " WHERE account_id = {aid:String}"
            " AND toDate(event_ts, 'Europe/Moscow') BETWEEN {d1:Date} AND {d2:Date}",
            parameters=params,
        ).result_rows
        if rows and int(rows[0][0] or 0) > 0:
            return True
    return False


def _collect_sales_report(
    account_id: str,
    from_day: date,
    to_day: date | None = None,
    *,
    task_name: str = "tasks.wb_collect.wb_finance_report",
    backfill_days: int | None = None,
) -> dict[str, Any]:
    run_id, started_at = new_run_context()
    wb = _wb_client("finance")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}

    ch_client = get_ch_client()
    redis_client = get_redis_client()
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    today = _moscow_today()
    end_day = min(to_day or today, today)
    start_day = min(max(from_day, endpoints.SALES_REPORT_EARLIEST_DAY), end_day)

    read_rows = 0
    inserted = 0
    completed_from: date | None = None
    completed_to: date | None = None
    try:
        with lock_scope(
            redis_client=redis_client,
            source="wb_finance_report",
            account_id=account_id,
            ttl_seconds=1800,
            auto_renew=True,
        ) as lock:
            for chunk_from, chunk_to in date_chunks(start_day, end_day, chunk_days=7):
                lock.ensure_held()
                lines = wb.sales_report_lines(chunk_from, chunk_to)
                read_rows += len(lines)
                rows = parse_sales_report_lines(lines, run_id=run_id, account_id=account_id)
                if not rows:
                    observe_empty_payload("wb_finance_report")
                inserted += insert_rows(
                    ch_client, "raw_wb_sales_report", RAW_WB_SALES_REPORT_COLUMNS, rows
                )
                if completed_from is None:
                    completed_from = chunk_from
                completed_to = chunk_to

            rejected_rows = max(0, read_rows - inserted)
            ingestion_stats = {
                "read_rows": read_rows,
                "accepted_rows": inserted,
                "filtered_out": 0,
                "rejected": rejected_rows,
            }
            if read_rows > 0 and inserted == 0:
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    "partial",
                    0,
                    "wb realization report rejected all rows",
                    meta={
                        "account_id": account_id,
                        "source": "wb_finance_report",
                        "from_day": start_day.isoformat(),
                        "to_day": end_day.isoformat(),
                        "reason": "all_rows_rejected_or_filtered",
                        "ingestion_stats": ingestion_stats,
                    },
                )
                return {
                    "status": "partial",
                    "reason": "all_rows_rejected_or_filtered",
                    "rows": 0,
                    "from_day": start_day.isoformat(),
                    "to_day": end_day.isoformat(),
                    "ingestion_stats": ingestion_stats,
                }
            if inserted == 0 and _wb_account_has_orders_or_sales(
                ch_client, account_id, start_day, end_day
            ):
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    "partial",
                    0,
                    "wb realization report returned 0 rows with existing orders/sales",
                    meta={
                        "account_id": account_id,
                        "source": "wb_finance_report",
                        "from_day": start_day.isoformat(),
                        "to_day": end_day.isoformat(),
                        "reason": "empty_finance_with_sales",
                        "ingestion_stats": ingestion_stats,
                    },
                )
                return {
                    "status": "partial",
                    "reason": "empty_finance_with_sales",
                    "rows": 0,
                    "from_day": start_day.isoformat(),
                    "to_day": end_day.isoformat(),
                    "ingestion_stats": ingestion_stats,
                }

            set_watermark(
                ch_client,
                "wb_finance_report",
                account_id,
                datetime.combine(end_day, datetime.min.time(), tzinfo=MOSCOW_TZ).astimezone(UTC),
            )
            reset_rate_limit_budget(
                redis_client, marketplace="wb", source="wb_finance_report", account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "wb realization report collected",
                meta={
                    "account_id": account_id,
                    "source": "wb_finance_report",
                    "from_day": start_day.isoformat(),
                    "to_day": end_day.isoformat(),
                    "ingestion_stats": ingestion_stats,
                },
            )
            return {
                "status": "success",
                "rows": inserted,
                "from_day": start_day.isoformat(),
                "to_day": end_day.isoformat(),
                "ingestion_stats": ingestion_stats,
            }
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="wb",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source="wb_finance_report",
                account_id=account_id,
                total_inserted=inserted,
                completed_from=completed_from,
                completed_to=completed_to,
                requested_from=start_day,
                requested_to=end_day,
                watermark=True,
                retry_kwargs={"account_id": account_id},
                backfill_days=backfill_days,
                min_retry_seconds=60,
            )
        log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
        raise
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
        raise
    finally:
        wb.close()


@shared_task(name="tasks.wb_collect.wb_finance_report")
@credentials.marketplace_task("wb")
def wb_finance_report(
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(
        ch_client,
        "wb",
        "finance",
        default_history_days=180,
        default_overlap_days=SALES_REPORT_LOOKBACK_DAYS,
    )
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    lookback = max(SALES_REPORT_LOOKBACK_DAYS, cfg["overlap_days"])
    today = _moscow_today()
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    end_day = parsed_to or today
    start_day = (
        min(parsed_from, end_day) if parsed_from is not None else end_day - timedelta(days=lookback)
    )
    return _collect_sales_report(
        account_id,
        start_day,
        end_day,
        task_name="tasks.wb_collect.wb_finance_report",
    )


@shared_task(name="tasks.wb_collect.wb_finance_report_backfill_days")
@credentials.marketplace_task("wb")
def wb_finance_report_backfill_days(
    days: int = 30,
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    today = _moscow_today()
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    end_day = parsed_to or today
    if parsed_from is not None:
        start_day = min(parsed_from, end_day)
        safe_days = max(1, (end_day - start_day).days + 1)
    else:
        safe_days = max(1, min(days, 730))
        start_day = end_day - timedelta(days=safe_days)
    result = _collect_sales_report(
        account_id,
        start_day,
        end_day,
        task_name="tasks.wb_collect.wb_finance_report_backfill_days",
        backfill_days=safe_days,
    )
    result["days"] = safe_days
    if result.get("status") in {"success", "partial"}:
        trigger_post_backfill_rebuild(safe_days, get_redis_client(), start_day=start_day)
    return result


@shared_task(name="tasks.wb_collect.wb_balance_snapshot")
@credentials.marketplace_task("wb")
def wb_balance_snapshot(account_id: str = WB_ACCOUNT_ID) -> dict[str, Any]:
    """The balance widget of the seller cabinet: current balance and the amount to withdraw."""
    task_name = "tasks.wb_collect.wb_balance_snapshot"
    run_id, started_at = new_run_context()
    wb = _wb_client("finance")
    if wb is None:
        return {"status": "skipped", "reason": "missing WB tokens"}
    ch_client = get_ch_client()
    try:
        payload = wb.account_balance()
        if "current" not in payload:
            raise RuntimeError(f"wb balance response without 'current': {str(payload)[:200]}")
        row = {
            "run_id": run_id,
            "marketplace": "wb",
            "account_id": account_id,
            "snapshot_ts": datetime.now(UTC).replace(microsecond=0),
            "balance": float(payload["current"]),
            "for_withdraw": float(payload.get("for_withdraw") or 0),
            "payload": json.dumps(payload, ensure_ascii=True),
        }
        insert_rows(ch_client, "raw_marketplace_balance", RAW_MARKETPLACE_BALANCE_COLUMNS, [row])
        log_task_run(ch_client, task_name, run_id, started_at, "success", 1, "wb balance")
        return {"status": "success", "balance": row["balance"], "for_withdraw": row["for_withdraw"]}
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise
    finally:
        wb.close()


RAW_WB_ADS_DAILY_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    "campaign_id",
    "impressions",
    "clicks",
    "cost",
    "orders",
    "revenue",
    "payload",
]

DIM_AD_CAMPAIGN_COLUMNS = [
    "campaign_id",
    "marketplace",
    "account_id",
    "title",
    "status",
    "daily_budget",
    "current_cpm",
    "current_cpc",
    "created_at",
    "updated_at",
]


@shared_task(name="tasks.wb_collect.wb_campaigns_snapshot")
@credentials.marketplace_task("wb")
def wb_campaigns_snapshot(account_id: str = WB_ACCOUNT_ID) -> dict[str, Any]:
    task_name = "tasks.wb_collect.wb_campaigns_snapshot"
    run_id, started_at = new_run_context()
    wb = _wb_client("promotion")
    ch_client = get_ch_client()
    if wb is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing WB tokens")
        return {"status": "skipped", "reason": "missing WB tokens"}
    ensure_marketplace_account_registered(ch_client, "wb", account_id)
    try:
        with lock_scope(
            redis_client=get_redis_client(),
            source="wb_campaigns",
            account_id=account_id,
            ttl_seconds=600,
            auto_renew=True,
        ):
            records = wb.promotion_campaigns()
            rows = parse_wb_campaigns(records, account_id=account_id)
            inserted = insert_rows(ch_client, "dim_ad_campaign", DIM_AD_CAMPAIGN_COLUMNS, rows)
            log_task_run(
                ch_client, task_name, run_id, started_at, "success", inserted, "wb campaigns"
            )
            return {"status": "success", "rows": inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise
    finally:
        wb.close()


@shared_task(name="tasks.wb_collect.wb_ads_daily")
@credentials.marketplace_task("wb")
def wb_ads_daily(
    days: int | None = None,
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    task_name = "tasks.wb_collect.wb_ads_daily"
    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    is_backfill = days is not None or date_from is not None
    if not is_backfill:
        cfg = get_dataset_sync_settings(ch_client, "wb", "ads", default_overlap_days=7)
        if not cfg["enabled"]:
            return {"status": "skipped", "reason": "disabled_in_sync_settings"}
        lookback_days = max(7, cfg["overlap_days"])
    else:
        lookback_days = max(1, min(days or 7, 365))

    wb = _wb_client("promotion")
    if wb is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing WB tokens")
        return {"status": "skipped", "reason": "missing WB tokens"}
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    today = _moscow_today()
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    end_day = parsed_to or today
    if parsed_from is not None:
        from_day = min(parsed_from, end_day)
        safe_days = max(1, (end_day - from_day).days + 1)
    else:
        safe_days = max(1, min(lookback_days, 365))
        from_day = end_day - timedelta(days=safe_days - 1)

    redis_client = get_redis_client()
    try:
        with lock_scope(
            redis_client=redis_client,
            source="wb_ads",
            account_id=account_id,
            ttl_seconds=900,
            auto_renew=True,
        ):
            campaigns = wb.promotion_campaigns()
            campaign_rows = parse_wb_campaigns(campaigns, account_id=account_id)
            if campaign_rows:
                insert_rows(ch_client, "dim_ad_campaign", DIM_AD_CAMPAIGN_COLUMNS, campaign_rows)
            campaign_ids = [
                int(c["advertId"] or c["id"])
                for c in campaigns
                if (c.get("advertId") or c.get("id")) is not None
            ]
            stats = wb.promotion_fullstats(campaign_ids, from_day, end_day)
            rows = parse_wb_ads_daily(stats, run_id=run_id, account_id=account_id)
            inserted = insert_rows(ch_client, "raw_wb_ads_daily", RAW_WB_ADS_DAILY_COLUMNS, rows)
            reset_rate_limit_budget(
                redis_client, marketplace="wb", source="wb_ads", account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "wb ads daily",
                meta={"account_id": account_id, "source": "wb_ads"},
            )
            if is_backfill:
                trigger_post_backfill_rebuild(safe_days, redis_client, start_day=from_day)
            return {"status": "success", "rows": inserted, "days": safe_days}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="wb",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source="wb_ads",
                account_id=account_id,
                total_inserted=0,
                completed_from=None,
                completed_to=None,
                requested_from=from_day,
                requested_to=end_day,
                watermark=False,
                retry_kwargs={
                    "account_id": account_id,
                    **({"days": safe_days} if is_backfill else {}),
                },
            )
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise
    finally:
        wb.close()


RAW_WB_AD_CLUSTERS_DAILY_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    "campaign_id",
    "product_id",
    "cluster_id",
    "norm_query",
    "impressions",
    "clicks",
    "adds_to_cart",
    "orders",
    "cost",
    "revenue",
    "avg_pos",
    "current_bid",
    "status",
    "payload",
]

MRT_AD_CLUSTER_STATS_COLUMNS = [
    "day",
    "marketplace",
    "account_id",
    "campaign_id",
    "product_id",
    "cluster_id",
    "norm_query",
    "impressions",
    "clicks",
    "adds_to_cart",
    "orders",
    "cost_rub",
    "revenue_rub",
    "ctr_pct",
    "cr_pct",
    "cpo_rub",
    "drr_pct",
    "avg_pos",
    "current_bid",
    "status",
    "maturity_tier",
    "updated_at",
]


def _extract_wb_cluster_items(
    ch_client: Any,
    account_id: str,
    campaigns: list[dict[str, Any]],
) -> list[tuple[int, int] | int]:
    items: list[tuple[int, int] | int] = []
    seen_pairs: set[tuple[int, int]] = set()
    campaigns_with_nms: set[int] = set()
    all_cids: list[int] = []

    def _add_pair(cid: int, nm: int) -> None:
        if cid <= 0:
            return
        if nm > 0:
            campaigns_with_nms.add(cid)
            if (cid, nm) not in seen_pairs:
                seen_pairs.add((cid, nm))
                items.append((cid, nm))

    for camp in campaigns:
        if not isinstance(camp, dict):
            continue
        raw_cid = camp.get("advertId") or camp.get("id")
        try:
            cid = int(raw_cid) if raw_cid is not None else 0
        except TypeError, ValueError:
            cid = 0
        if cid <= 0:
            continue
        all_cids.append(cid)

        for key in ("nms", "nm_ids", "nmIds"):
            raw_nms = camp.get(key)
            if isinstance(raw_nms, list):
                for nm in raw_nms:
                    with contextlib.suppress(TypeError, ValueError):
                        _add_pair(cid, int(nm))

        auto_params = camp.get("autoParams")
        if isinstance(auto_params, dict) and isinstance(auto_params.get("nms"), list):
            for nm in auto_params["nms"]:
                with contextlib.suppress(TypeError, ValueError):
                    _add_pair(cid, int(nm))

        for params_key in ("unitedParams", "params"):
            params_list = camp.get(params_key)
            if isinstance(params_list, list):
                for block in params_list:
                    if isinstance(block, dict) and isinstance(block.get("nms"), list):
                        for nm in block["nms"]:
                            with contextlib.suppress(TypeError, ValueError):
                                _add_pair(cid, int(nm))

    with contextlib.suppress(Exception):
        rule_rows = ch_client.query(
            "SELECT campaign_id, product_id FROM dim_ad_rule FINAL"
            " WHERE marketplace = 'wb' AND account_id = {aid:String} AND is_active = 1",
            parameters={"aid": account_id},
        ).result_rows
        for raw_cid, raw_pid in rule_rows:
            with contextlib.suppress(TypeError, ValueError):
                cid = int(raw_cid)
                if cid > 0 and cid not in all_cids:
                    all_cids.append(cid)
                if raw_pid and str(raw_pid).isdigit():
                    _add_pair(cid, int(raw_pid))

    if not all_cids:
        with contextlib.suppress(Exception):
            camp_rows = ch_client.query(
                "SELECT campaign_id FROM dim_ad_campaign FINAL"
                " WHERE marketplace = 'wb' AND account_id = {aid:String}",
                parameters={"aid": account_id},
            ).result_rows
            for (raw_cid,) in camp_rows:
                with contextlib.suppress(TypeError, ValueError):
                    cid = int(raw_cid)
                    if cid > 0 and cid not in all_cids:
                        all_cids.append(cid)

    for cid in all_cids:
        if cid not in campaigns_with_nms and (cid, 0) not in seen_pairs:
            seen_pairs.add((cid, 0))
            items.append(cid)

    return items


def _build_cluster_mart_rows(raw_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = datetime.now(UTC).replace(microsecond=0)
    grouped: dict[tuple[date, str, str, str, str], dict[str, Any]] = {}
    for r in raw_rows:
        key = (
            r["day"],
            str(r["account_id"]),
            str(r["campaign_id"]),
            str(r.get("product_id") or ""),
            str(r["cluster_id"]),
        )
        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = {
                "day": r["day"],
                "marketplace": "wb",
                "account_id": str(r["account_id"]),
                "campaign_id": str(r["campaign_id"]),
                "product_id": str(r.get("product_id") or ""),
                "cluster_id": str(r["cluster_id"]),
                "norm_query": str(r.get("norm_query") or r["cluster_id"]),
                "impressions": int(r.get("impressions") or 0),
                "clicks": int(r.get("clicks") or 0),
                "adds_to_cart": int(r.get("adds_to_cart") or 0),
                "orders": int(r.get("orders") or 0),
                "cost_rub": float(r.get("cost") or 0.0),
                "revenue_rub": float(r.get("revenue") or 0.0),
                "avg_pos_sum": float(r.get("avg_pos") or 0.0)
                if float(r.get("avg_pos") or 0.0) > 0
                else 0.0,
                "avg_pos_cnt": 1 if float(r.get("avg_pos") or 0.0) > 0 else 0,
                "current_bid": float(r.get("current_bid") or 0.0)
                if float(r.get("current_bid") or 0.0) > 0
                else None,
                "status": str(r.get("status") or "active"),
            }
        else:
            bucket["impressions"] += int(r.get("impressions") or 0)
            bucket["clicks"] += int(r.get("clicks") or 0)
            bucket["adds_to_cart"] += int(r.get("adds_to_cart") or 0)
            bucket["orders"] += int(r.get("orders") or 0)
            bucket["cost_rub"] += float(r.get("cost") or 0.0)
            bucket["revenue_rub"] += float(r.get("revenue") or 0.0)
            if float(r.get("avg_pos") or 0.0) > 0:
                bucket["avg_pos_sum"] += float(r["avg_pos"])
                bucket["avg_pos_cnt"] += 1
            if float(r.get("current_bid") or 0.0) > 0:
                bucket["current_bid"] = float(r["current_bid"])
            if r.get("status") == "excluded":
                bucket["status"] = "excluded"

    mart_rows: list[dict[str, Any]] = []
    for bucket in grouped.values():
        impressions = bucket["impressions"]
        clicks = bucket["clicks"]
        adds_to_cart = bucket["adds_to_cart"]
        orders = bucket["orders"]
        cost_rub = round(bucket["cost_rub"], 2)
        revenue_rub = round(bucket["revenue_rub"], 2)
        ctr_pct = round((clicks / impressions) * 100.0, 4) if impressions > 0 else 0.0
        cr_pct = round((orders / clicks) * 100.0, 4) if clicks > 0 else 0.0
        cpo_rub = round(cost_rub / orders, 2) if orders > 0 else None
        drr_pct = round((cost_rub / revenue_rub) * 100.0, 2) if revenue_rub > 0.0 else None
        avg_pos = (
            round(bucket["avg_pos_sum"] / bucket["avg_pos_cnt"], 2)
            if bucket["avg_pos_cnt"] > 0
            else None
        )
        maturity_tier = classify_maturity_tier(impressions, clicks, adds_to_cart, orders)
        mart_rows.append(
            {
                "day": bucket["day"],
                "marketplace": "wb",
                "account_id": bucket["account_id"],
                "campaign_id": bucket["campaign_id"],
                "product_id": bucket["product_id"],
                "cluster_id": bucket["cluster_id"],
                "norm_query": bucket["norm_query"],
                "impressions": impressions,
                "clicks": clicks,
                "adds_to_cart": adds_to_cart,
                "orders": orders,
                "cost_rub": cost_rub,
                "revenue_rub": revenue_rub,
                "ctr_pct": ctr_pct,
                "cr_pct": cr_pct,
                "cpo_rub": cpo_rub,
                "drr_pct": drr_pct,
                "avg_pos": avg_pos,
                "current_bid": bucket["current_bid"],
                "status": bucket["status"],
                "maturity_tier": maturity_tier,
                "updated_at": now,
            }
        )
    return mart_rows


@shared_task(name="tasks.wb_collect.wb_ad_clusters_daily")
@credentials.marketplace_task("wb")
def wb_ad_clusters_daily(
    days: int | None = None,
    account_id: str = WB_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    task_name = "tasks.wb_collect.wb_ad_clusters_daily"
    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    is_backfill = days is not None or date_from is not None
    if not is_backfill:
        cfg = get_dataset_sync_settings(ch_client, "wb", "ads", default_overlap_days=7)
        if not cfg["enabled"]:
            return {"status": "skipped", "reason": "disabled_in_sync_settings"}
        lookback_days = max(7, cfg["overlap_days"])
    else:
        lookback_days = max(1, min(days or 7, 90))

    wb = _wb_client("promotion")
    if wb is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing WB tokens")
        return {"status": "skipped", "reason": "missing WB tokens"}
    ensure_marketplace_account_registered(ch_client, "wb", account_id)

    today = _moscow_today()
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    end_day = parsed_to or today
    if parsed_from is not None:
        from_day = min(parsed_from, end_day)
        safe_days = max(1, (end_day - from_day).days + 1)
    else:
        safe_days = max(1, min(lookback_days, 90))
        from_day = end_day - timedelta(days=safe_days - 1)

    redis_client = get_redis_client()
    try:
        with lock_scope(
            redis_client=redis_client,
            source="wb_ad_clusters",
            account_id=account_id,
            ttl_seconds=900,
            auto_renew=True,
        ):
            campaigns = wb.promotion_campaigns()
            cluster_items = _extract_wb_cluster_items(ch_client, account_id, campaigns)
            if not cluster_items:
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    "success",
                    0,
                    "wb ad clusters: no campaigns",
                )
                return {"status": "success", "rows": 0, "mart_rows": 0, "days": safe_days}

            records = wb.promotion_cluster_stats(cluster_items, from_day, end_day)
            raw_rows = parse_wb_ad_clusters(
                records,
                run_id=run_id,
                account_id=account_id,
                default_day=end_day,
            )
            inserted_raw = insert_rows(
                ch_client,
                "raw_wb_ad_clusters_daily",
                RAW_WB_AD_CLUSTERS_DAILY_COLUMNS,
                raw_rows,
            )
            mart_rows = _build_cluster_mart_rows(raw_rows)
            inserted_mart = insert_rows(
                ch_client,
                "mrt_ad_cluster_stats",
                MRT_AD_CLUSTER_STATS_COLUMNS,
                mart_rows,
            )
            reset_rate_limit_budget(
                redis_client, marketplace="wb", source="wb_ad_clusters", account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted_raw,
                f"wb ad clusters daily (mart={inserted_mart})",
                meta={"account_id": account_id, "source": "wb_ad_clusters"},
            )
            return {
                "status": "success",
                "rows": inserted_raw,
                "mart_rows": inserted_mart,
                "days": safe_days,
            }
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="wb",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source="wb_ad_clusters",
                account_id=account_id,
                total_inserted=0,
                completed_from=None,
                completed_to=None,
                requested_from=from_day,
                requested_to=end_day,
                watermark=False,
                retry_kwargs={"account_id": account_id},
                backfill_days=days,
            )
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise
    finally:
        wb.close()
