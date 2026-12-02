"""Ozon collection tasks."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.collection import collect_snapshot, insert_rows
from app.utils.locking import LockNotAcquiredError, lock_scope
from app.utils.metrics import observe_empty_payload
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context
from app.utils.watermarks import get_watermark, set_watermark

from collectors.ozon import endpoints
from collectors.ozon.client import OzonApiClient, OzonPerformanceClient
from collectors.ozon.errors import is_capability_error
from collectors.ozon.parsers import (
    parse_ads_daily,
    parse_finance_accruals,
    parse_finance_balance,
    parse_postings,
    parse_stocks,
)
from common.finance import FINANCE_CATEGORIES

LOGGER = logging.getLogger(__name__)

OZON_ACCOUNT_ID = os.getenv("OZON_ACCOUNT_ID", "default")
# Ozon dates accruals and ad statistics by the Moscow calendar day
OZON_TZ = ZoneInfo("Europe/Moscow")
# accruals of recent days are still being posted, so every run re-reads them
FINANCE_LOOKBACK_DAYS = 3
ADS_LOOKBACK_DAYS = 3

RAW_OZON_FINANCE_BALANCE_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    *FINANCE_CATEGORIES,
    "net_accrued",
    "payouts",
    "opening_balance",
    "closing_balance",
    "services",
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

# the seller's balance history starts with the first sale; the method answers zeros before
FINANCE_BALANCE_EARLIEST_DAY = date(2022, 1, 1)
FINANCE_BALANCE_LOOKBACK_DAYS = 3

RAW_OZON_POSTINGS_COLUMNS = [
    "run_id",
    "account_id",
    "posting_number",
    "status",
    "created_at",
    "in_process_at",
    "shipped_at",
    "delivered_at",
    "canceled_at",
    "ozon_warehouse_id",
    "payload",
]

RAW_OZON_POSTING_ITEMS_COLUMNS = [
    "run_id",
    "account_id",
    "posting_number",
    "ozon_product_id",
    "offer_id",
    "name",
    "quantity",
    "price",
    "payout",
    "payload",
]

RAW_OZON_STOCKS_COLUMNS = [
    "run_id",
    "account_id",
    "snapshot_ts",
    "ozon_product_id",
    "offer_id",
    "warehouse_id",
    "present",
    "reserved",
    "payload",
]

RAW_OZON_ADS_COLUMNS = [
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

RAW_OZON_FINANCE_COLUMNS = [
    "run_id",
    "account_id",
    "operation_id",
    "operation_ts",
    "type",
    "amount",
    "currency",
    "source",
    "payload",
]


def _ozon_client() -> OzonApiClient | None:
    client_id = credentials.value("OZON_CLIENT_ID")
    api_key = credentials.value("OZON_API_KEY")
    if not client_id or not api_key:
        return None
    return OzonApiClient(client_id=client_id, api_key=api_key)


def _ozon_performance_client() -> OzonPerformanceClient | None:
    client_id = credentials.value("OZON_PERF_CLIENT_ID").strip()
    client_secret = credentials.value("OZON_PERF_CLIENT_SECRET").strip()
    if not client_id or not client_secret:
        return None
    return OzonPerformanceClient(client_id=client_id, client_secret=client_secret)


def _ozon_today() -> date:
    return datetime.now(OZON_TZ).date()


def _postings_schemas() -> tuple[str, ...]:
    raw = os.getenv("OZON_POSTINGS_SCHEMAS", "fbs,fbo")
    items = [item.strip().lower() for item in raw.split(",") if item.strip()]
    valid = [item for item in items if item in {"fbs", "fbo"}]
    if not valid:
        return ("fbs",)
    return tuple(dict.fromkeys(valid))


def _capability_detail(exc: Exception) -> str:
    """Status, path and a short body of the failed call, so a skip stays diagnosable."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return str(exc)[:300]
    request = exc.request
    body = " ".join(exc.response.text.split())[:300]
    return f"{exc.response.status_code} {request.method} {request.url.path}: {body}"


def _log_capability_skip(
    ch_client: Any,
    task_name: str,
    run_id: str,
    started_at: datetime,
    source: str,
    exc: Exception,
) -> None:
    detail = _capability_detail(exc)
    LOGGER.warning("ozon %s capability unavailable: %s", source, detail)
    log_task_run(
        ch_client,
        task_name,
        run_id,
        started_at,
        "skipped",
        0,
        f"ozon {source} capability unavailable: {detail}",
        meta={"capability": source, "reason": "unavailable_or_forbidden", "error": detail},
    )


# -- Postings tasks --


def _collect_postings(account_id: str, from_ts: datetime | None = None) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_postings_incremental"
    run_id, started_at = new_run_context()
    ozon = _ozon_client()
    if ozon is None:
        return {"status": "skipped", "reason": "missing Ozon credentials"}

    redis_client = get_redis_client()
    with lock_scope(
        redis_client=redis_client,
        source="ozon_postings",
        account_id=account_id,
        ttl_seconds=1200,
        auto_renew=True,
    ):
        ch_client = get_ch_client()
        try:
            watermark = from_ts or get_watermark(ch_client, "ozon_postings", account_id)
            now_ts = datetime.now(UTC)
            records = ozon.postings_since(
                from_ts=watermark,
                to_ts=now_ts,
                schemas=_postings_schemas(),
            )
            if not records:
                observe_empty_payload("ozon_postings")
            posting_rows, item_rows = parse_postings(records, run_id=run_id, account_id=account_id)

            inserted = insert_rows(
                ch_client,
                "raw_ozon_postings",
                RAW_OZON_POSTINGS_COLUMNS,
                posting_rows,
            )
            inserted += insert_rows(
                ch_client,
                "raw_ozon_posting_items",
                RAW_OZON_POSTING_ITEMS_COLUMNS,
                item_rows,
            )

            set_watermark(ch_client, "ozon_postings", account_id, now_ts)
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "ozon postings collected",
            )
            return {"status": "success", "rows": inserted, "watermark": now_ts.isoformat()}
        except Exception as exc:
            if is_capability_error(exc):
                _log_capability_skip(ch_client, task_name, run_id, started_at, "postings", exc)
                return {"status": "skipped", "reason": "capability_unavailable"}
            log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
            raise


@shared_task(name="tasks.ozon_collect.ozon_postings_incremental")
@credentials.marketplace_task("ozon")
def ozon_postings_incremental(account_id: str = OZON_ACCOUNT_ID) -> dict[str, Any]:
    try:
        return _collect_postings(account_id=account_id)
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


@shared_task(name="tasks.ozon_collect.ozon_postings_backfill_days")
@credentials.marketplace_task("ozon")
def ozon_postings_backfill_days(
    days: int = 14, account_id: str = OZON_ACCOUNT_ID
) -> dict[str, Any]:
    safe_days = max(1, min(days, 730))
    try:
        result = _collect_postings(
            account_id=account_id, from_ts=datetime.now(UTC) - timedelta(days=safe_days)
        )
        result["days"] = safe_days
        return result
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


# -- Finance tasks --


def _finance_start_day(watermark: datetime, today: date) -> date:
    start = watermark.astimezone(OZON_TZ).date() - timedelta(days=FINANCE_LOOKBACK_DAYS)
    return min(max(start, endpoints.FINANCE_ACCRUAL_EARLIEST_DAY), today)


def _accrual_type_names(ozon: OzonApiClient) -> dict[int, str]:
    """Type names only label rows, so a failing dictionary must not block collection."""
    try:
        return ozon.finance_accrual_types()
    except Exception:
        LOGGER.warning("ozon accrual types unavailable; rows are labelled by type id")
        return {}


def _collect_finance(account_id: str, from_day: date | None = None) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_finance_incremental"
    run_id, started_at = new_run_context()
    ozon = _ozon_client()
    if ozon is None:
        return {"status": "skipped", "reason": "missing Ozon credentials"}

    redis_client = get_redis_client()
    with lock_scope(
        redis_client=redis_client,
        source="ozon_finance",
        account_id=account_id,
        ttl_seconds=1200,
        auto_renew=True,
    ):
        ch_client = get_ch_client()
        try:
            today = _ozon_today()
            if from_day is None:
                start_day = _finance_start_day(
                    get_watermark(ch_client, "ozon_finance", account_id), today
                )
            else:
                start_day = min(max(from_day, endpoints.FINANCE_ACCRUAL_EARLIEST_DAY), today)
            type_names = _accrual_type_names(ozon)

            inserted = 0
            day = start_day
            while day <= today:
                records = ozon.finance_accruals_for_day(day)
                rows = parse_finance_accruals(
                    records, run_id=run_id, account_id=account_id, type_names=type_names
                )
                inserted += insert_rows(
                    ch_client,
                    "raw_ozon_finance_ops",
                    RAW_OZON_FINANCE_COLUMNS,
                    rows,
                )
                day += timedelta(days=1)

            # written once: watermarks share a second-precision updated_at, so several
            # writes per run would be ambiguous; re-reading after a failure is idempotent
            today_start = datetime.combine(today, datetime.min.time(), tzinfo=OZON_TZ)
            set_watermark(ch_client, "ozon_finance", account_id, today_start.astimezone(UTC))

            if inserted == 0:
                observe_empty_payload("ozon_finance")
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "ozon finance accruals collected",
                meta={"from_day": start_day.isoformat(), "to_day": today.isoformat()},
            )
            return {
                "status": "success",
                "rows": inserted,
                "from_day": start_day.isoformat(),
                "to_day": today.isoformat(),
            }
        except Exception as exc:
            if is_capability_error(exc):
                _log_capability_skip(ch_client, task_name, run_id, started_at, "finance", exc)
                return {"status": "skipped", "reason": "capability_unavailable"}
            log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
            raise


def _collect_finance_balance(account_id: str, from_day: date) -> dict[str, Any]:
    """Daily balance rows from ``from_day`` to today and a snapshot of the current balance."""
    task_name = "tasks.ozon_collect.ozon_finance_balance"
    run_id, started_at = new_run_context()
    ozon = _ozon_client()
    if ozon is None:
        return {"status": "skipped", "reason": "missing Ozon credentials"}

    redis_client = get_redis_client()
    with lock_scope(
        redis_client=redis_client,
        source="ozon_finance_balance",
        account_id=account_id,
        ttl_seconds=1200,
        auto_renew=True,
    ):
        ch_client = get_ch_client()
        try:
            today = _ozon_today()
            start_day = min(max(from_day, FINANCE_BALANCE_EARLIEST_DAY), today)
            rows: list[dict[str, Any]] = []
            day = start_day
            while day <= today:
                rows.append(
                    parse_finance_balance(
                        ozon.finance_balance(day, day),
                        day=day,
                        run_id=run_id,
                        account_id=account_id,
                    )
                )
                day += timedelta(days=1)
            inserted = insert_rows(
                ch_client, "raw_ozon_finance_balance", RAW_OZON_FINANCE_BALANCE_COLUMNS, rows
            )
            # today's closing balance is the balance the seller cabinet shows right now
            current = rows[-1]
            insert_rows(
                ch_client,
                "raw_marketplace_balance",
                RAW_MARKETPLACE_BALANCE_COLUMNS,
                [
                    {
                        "run_id": run_id,
                        "marketplace": "ozon",
                        "account_id": account_id,
                        "snapshot_ts": datetime.now(UTC).replace(microsecond=0),
                        "balance": current["closing_balance"],
                        "for_withdraw": None,
                        "payload": current["payload"],
                    }
                ],
            )
            set_watermark(
                ch_client,
                "ozon_finance_balance",
                account_id,
                datetime.combine(today, datetime.min.time(), tzinfo=OZON_TZ).astimezone(UTC),
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "ozon balance collected",
                meta={"from_day": start_day.isoformat(), "to_day": today.isoformat()},
            )
            return {
                "status": "success",
                "rows": inserted,
                "balance": current["closing_balance"],
                "from_day": start_day.isoformat(),
                "to_day": today.isoformat(),
            }
        except Exception as exc:
            if is_capability_error(exc):
                _log_capability_skip(ch_client, task_name, run_id, started_at, "balance", exc)
                return {"status": "skipped", "reason": "capability_unavailable"}
            log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
            raise


@shared_task(name="tasks.ozon_collect.ozon_finance_balance")
@credentials.marketplace_task("ozon")
def ozon_finance_balance(account_id: str = OZON_ACCOUNT_ID) -> dict[str, Any]:
    try:
        return _collect_finance_balance(
            account_id=account_id,
            from_day=_ozon_today() - timedelta(days=FINANCE_BALANCE_LOOKBACK_DAYS),
        )
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


@shared_task(name="tasks.ozon_collect.ozon_finance_balance_backfill_days")
@credentials.marketplace_task("ozon")
def ozon_finance_balance_backfill_days(
    days: int = 30, account_id: str = OZON_ACCOUNT_ID
) -> dict[str, Any]:
    safe_days = max(1, min(days, 730))
    try:
        result = _collect_finance_balance(
            account_id=account_id, from_day=_ozon_today() - timedelta(days=safe_days)
        )
        result["days"] = safe_days
        return result
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


@shared_task(name="tasks.ozon_collect.ozon_finance_incremental")
@credentials.marketplace_task("ozon")
def ozon_finance_incremental(account_id: str = OZON_ACCOUNT_ID) -> dict[str, Any]:
    try:
        return _collect_finance(account_id=account_id)
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


@shared_task(name="tasks.ozon_collect.ozon_finance_backfill_days")
@credentials.marketplace_task("ozon")
def ozon_finance_backfill_days(days: int = 30, account_id: str = OZON_ACCOUNT_ID) -> dict[str, Any]:
    safe_days = max(1, min(days, 730))
    try:
        result = _collect_finance(
            account_id=account_id, from_day=_ozon_today() - timedelta(days=safe_days)
        )
        result["days"] = safe_days
        return result
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


# -- Stocks tasks --


@shared_task(name="tasks.ozon_collect.ozon_stocks_snapshot")
@credentials.marketplace_task("ozon")
def ozon_stocks_snapshot(account_id: str = OZON_ACCOUNT_ID) -> dict[str, Any]:
    ozon = _ozon_client()
    if ozon is None:
        return {"status": "skipped", "reason": "missing Ozon credentials"}

    def fetch() -> list[dict[str, Any]]:
        items = ozon.stocks()
        skus = [
            int(stock["sku"])
            for item in items
            for stock in item.get("stocks") or []
            if isinstance(stock, dict) and str(stock.get("sku") or "").isdigit()
        ]
        try:
            fbo_rows = ozon.fbo_stocks(skus)
        except Exception as exc:
            # FBO stocks need the analytics role; FBS stocks are still worth storing
            if not is_capability_error(exc):
                raise
            LOGGER.warning("ozon FBO stocks unavailable: %s", exc)
            fbo_rows = []
        return items + fbo_rows

    return collect_snapshot(
        task_name="tasks.ozon_collect.ozon_stocks_snapshot",
        source="ozon_stocks",
        account_id=account_id,
        fetch_fn=fetch,
        parse_fn=parse_stocks,
        columns=RAW_OZON_STOCKS_COLUMNS,
        table="raw_ozon_stocks",
    )


# -- Ads tasks --


@shared_task(name="tasks.ozon_collect.ozon_ads_daily")
@credentials.marketplace_task("ozon")
def ozon_ads_daily(
    target_day: str | None = None, account_id: str = OZON_ACCOUNT_ID
) -> dict[str, Any]:
    """Collect Performance API daily campaign stats (``target_day`` or the last days)."""
    task_name = "tasks.ozon_collect.ozon_ads_daily"
    run_id, started_at = new_run_context()
    performance = _ozon_performance_client()
    if performance is None:
        ch_client = get_ch_client()
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "skipped",
            0,
            "ozon ads disabled: missing OZON_PERF_CLIENT_ID / OZON_PERF_CLIENT_SECRET",
            meta={"capability": "ads", "reason": "missing_performance_credentials"},
        )
        return {"status": "skipped", "reason": "missing_performance_credentials"}

    if target_day:
        from_day = to_day = date.fromisoformat(target_day)
    else:
        # statistics of the last days are still adjusted by Ozon, so they are re-read
        to_day = _ozon_today() - timedelta(days=1)
        from_day = to_day - timedelta(days=ADS_LOOKBACK_DAYS - 1)

    redis_client = get_redis_client()
    try:
        with lock_scope(
            redis_client=redis_client,
            source="ozon_ads",
            account_id=account_id,
            ttl_seconds=900,
            auto_renew=True,
        ):
            ch_client = get_ch_client()
            try:
                records = performance.daily_stats(from_day, to_day)
                if not records:
                    observe_empty_payload("ozon_ads")
                rows = parse_ads_daily(records, run_id=run_id, account_id=account_id)
                inserted = insert_rows(ch_client, "raw_ozon_ads_daily", RAW_OZON_ADS_COLUMNS, rows)
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    "success",
                    inserted,
                    "ozon ads daily",
                )
                return {
                    "status": "success",
                    "rows": inserted,
                    "from_day": from_day.isoformat(),
                    "to_day": to_day.isoformat(),
                }
            except Exception as exc:
                if is_capability_error(exc):
                    _log_capability_skip(ch_client, task_name, run_id, started_at, "ads", exc)
                    return {"status": "skipped", "reason": "capability_unavailable"}
                log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
                raise
            finally:
                performance.close()
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


# -- PR #72 collection tasks (migrations 0044-0048) --

RAW_OZON_REALIZATION_REPORTS_COLUMNS = [
    "run_id",
    "account_id",
    "month",
    "row_number",
    "ozon_product_id",
    "offer_id",
    "seller_price",
    "sale_qty",
    "sale_amount",
    "sale_commission",
    "return_qty",
    "return_amount",
    "return_commission",
    "net_accrued",
    "payload",
]

RAW_OZON_CIS_BUYOUTS_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    "posting_number",
    "sku",
    "offer_id",
    "product_name",
    "quantity",
    "seller_price",
    "amount",
    "commission",
    "payout",
    "payload",
]

RAW_OZON_CAMPAIGNS_COLUMNS = [
    "run_id",
    "account_id",
    "campaign_id",
    "title",
    "state",
    "adv_object_type",
    "daily_budget",
    "payload",
]

RAW_OZON_SKU_AD_REPORTS_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    "campaign_id",
    "sku",
    "offer_id",
    "title",
    "impressions",
    "clicks",
    "cost",
    "orders",
    "revenue",
    "payload",
]


@shared_task(name="tasks.ozon_collect.ozon_campaigns_snapshot")
@credentials.marketplace_task("ozon")
def ozon_campaigns_snapshot(account_id: str = OZON_ACCOUNT_ID) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_campaigns_snapshot"
    run_id, started_at = new_run_context()
    performance = _ozon_performance_client()
    ch_client = get_ch_client()
    if performance is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing credentials")
        return {"status": "skipped", "reason": "missing_performance_credentials"}
    try:
        with (
            lock_scope(
                redis_client=get_redis_client(),
                source="ozon_campaigns_snapshot",
                account_id=account_id,
                ttl_seconds=600,
                auto_renew=True,
            ),
            performance,
        ):
            records = performance.campaigns()
        from common.funnel_economics import campaign_metadata_rows

        tuples = campaign_metadata_rows(records, run_id=run_id, account_id=account_id)
        rows = [dict(zip(RAW_OZON_CAMPAIGNS_COLUMNS, t, strict=False)) for t in tuples]
        inserted = insert_rows(ch_client, "raw_ozon_campaigns", RAW_OZON_CAMPAIGNS_COLUMNS, rows)
        log_task_run(
            ch_client, task_name, run_id, started_at, "success", inserted, "ozon campaigns snapshot"
        )
        return {"status": "success", "rows": inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise


@shared_task(name="tasks.ozon_collect.ozon_realization_monthly")
@credentials.marketplace_task("ozon")
def ozon_realization_monthly(
    year_month: str | None = None, account_id: str = OZON_ACCOUNT_ID
) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_realization_monthly"
    run_id, started_at = new_run_context()
    ozon = _ozon_client()
    ch_client = get_ch_client()
    if ozon is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing credentials")
        return {"status": "skipped", "reason": "missing_credentials"}
    if year_month:
        parts = year_month.split("-")[:2]
        y, m = int(parts[0]), int(parts[1])
    else:
        prev = date.today().replace(day=1) - timedelta(days=1)
        y, m = prev.year, prev.month
    month_date = date(y, m, 1)
    try:
        with (
            lock_scope(
                redis_client=get_redis_client(),
                source="ozon_realization_monthly",
                account_id=account_id,
                ttl_seconds=600,
                auto_renew=True,
            ),
            ozon,
        ):
            payload = ozon.finance_realization(y, m)
        raw_rows = payload.get("rows") if isinstance(payload, dict) else []
        if not raw_rows and isinstance(payload.get("result"), dict):
            raw_rows = payload["result"].get("rows") or []
        items_list = raw_rows if isinstance(raw_rows, list) else []
        rows = []
        for idx, item in enumerate(items_list):
            if not isinstance(item, dict):
                continue
            ozon_product_id = int(item.get("ozon_product_id") or item.get("sku") or 0)
            offer_id = str(item.get("offer_id") or "")
            seller_price = float(item.get("seller_price") or item.get("price") or 0.0)
            sale_qty = int(
                item.get("sale_qty") or item.get("delivery_commission", {}).get("quantity") or 0
            )
            sale_amount = float(item.get("sale_amount") or item.get("price_with_vat") or 0.0)
            sale_commission = float(
                item.get("sale_commission") or item.get("commission_ratio") or 0.0
            )
            return_qty = int(item.get("return_qty") or 0)
            return_amount = float(item.get("return_amount") or 0.0)
            return_commission = float(item.get("return_commission") or 0.0)
            net_accrued = float(item.get("net_accrued") or (sale_amount - return_amount))
            rows.append(
                {
                    "run_id": run_id,
                    "account_id": account_id,
                    "month": month_date,
                    "row_number": idx + 1,
                    "ozon_product_id": ozon_product_id,
                    "offer_id": offer_id,
                    "seller_price": seller_price,
                    "sale_qty": sale_qty,
                    "sale_amount": sale_amount,
                    "sale_commission": sale_commission,
                    "return_qty": return_qty,
                    "return_amount": return_amount,
                    "return_commission": return_commission,
                    "net_accrued": net_accrued,
                    "payload": json.dumps(item, ensure_ascii=False),
                }
            )
        inserted = insert_rows(
            ch_client,
            "raw_ozon_realization_reports",
            RAW_OZON_REALIZATION_REPORTS_COLUMNS,
            rows,
        )
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "success",
            inserted,
            f"realization {y}-{m:02d}",
        )
        return {"status": "success", "rows": inserted, "year_month": f"{y}-{m:02d}"}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise


@shared_task(name="tasks.ozon_collect.ozon_cis_buyouts_daily")
@credentials.marketplace_task("ozon")
def ozon_cis_buyouts_daily(
    target_day: str | None = None, account_id: str = OZON_ACCOUNT_ID
) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_cis_buyouts_daily"
    run_id, started_at = new_run_context()
    ozon = _ozon_client()
    ch_client = get_ch_client()
    if ozon is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing credentials")
        return {"status": "skipped", "reason": "missing_credentials"}
    if target_day:
        from_day = to_day = date.fromisoformat(target_day)
    else:
        to_day = _ozon_today() - timedelta(days=1)
        from_day = to_day - timedelta(days=14)
    try:
        with (
            lock_scope(
                redis_client=get_redis_client(),
                source="ozon_cis_buyouts_daily",
                account_id=account_id,
                ttl_seconds=600,
                auto_renew=True,
            ),
            ozon,
        ):
            payload = ozon.finance_buyouts(from_day, to_day)
        items = payload.get("products") or [] if isinstance(payload, dict) else []
        rows = []
        for item in items:
            if not isinstance(item, dict):
                continue
            posting_number = str(item.get("posting_number") or "")
            sku = int(item.get("sku") or 0)
            day_str = str(item.get("day") or item.get("date") or to_day.isoformat())[:10]
            d = date.fromisoformat(day_str)
            offer_id = str(item.get("offer_id") or "")
            name = str(item.get("name") or item.get("title") or "")
            quantity = int(item.get("quantity") or 1)
            seller_price = float(
                item.get("seller_price_per_instance") or item.get("seller_price") or 0.0
            )
            amount = float(item.get("amount") or 0.0)
            commission = float(item.get("commission") or 0.0)
            payout = float(item.get("payout") or (amount - commission))
            rows.append(
                {
                    "run_id": run_id,
                    "account_id": account_id,
                    "day": d,
                    "posting_number": posting_number,
                    "sku": sku,
                    "offer_id": offer_id,
                    "product_name": name,
                    "quantity": quantity,
                    "seller_price": seller_price,
                    "amount": amount,
                    "commission": commission,
                    "payout": payout,
                    "payload": json.dumps(item, ensure_ascii=False),
                }
            )
        inserted = insert_rows(
            ch_client, "raw_ozon_cis_buyouts", RAW_OZON_CIS_BUYOUTS_COLUMNS, rows
        )
        log_task_run(
            ch_client, task_name, run_id, started_at, "success", inserted, "ozon cis buyouts"
        )
        return {"status": "success", "rows": inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise


@shared_task(name="tasks.ozon_collect.ozon_sku_ad_reports_daily")
@credentials.marketplace_task("ozon")
def ozon_sku_ad_reports_daily(
    target_day: str | None = None, account_id: str = OZON_ACCOUNT_ID
) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_sku_ad_reports_daily"
    run_id, started_at = new_run_context()
    performance = _ozon_performance_client()
    ch_client = get_ch_client()
    if performance is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing credentials")
        return {"status": "skipped", "reason": "missing_performance_credentials"}
    if target_day:
        from_day = to_day = date.fromisoformat(target_day)
    else:
        to_day = _ozon_today() - timedelta(days=1)
        from_day = to_day - timedelta(days=ADS_LOOKBACK_DAYS - 1)
    try:
        total_inserted = 0
        with (
            lock_scope(
                redis_client=get_redis_client(),
                source="ozon_sku_ad_reports_daily",
                account_id=account_id,
                ttl_seconds=1800,
                auto_renew=True,
            ) as lock,
            performance,
        ):
            c_list = performance.campaigns()
            c_ids = [str(c["id"]) for c in c_list if c.get("id")]
            if c_ids:
                from collectors.ozon.sku_ad_reports import (
                    cache_key,
                    fetch_report,
                    group_campaigns_into_batches,
                    load_active_job,
                    parse_sku_report_payload,
                    rows_to_clickhouse_tuples,
                )

                all_rows: list[dict[str, Any]] = []
                for batch in group_campaigns_into_batches(c_ids, batch_size=10):
                    lock.ensure_held()
                    pkey = cache_key(account_id, batch, from_day, to_day)
                    active_job = load_active_job(ch_client, account_id, "sku_ads", pkey)
                    existing_uuid = (
                        str(active_job["job_uuid"])
                        if active_job and active_job.get("job_uuid")
                        else None
                    )
                    _, _job_uuid, data = fetch_report(
                        performance,
                        batch,
                        from_day,
                        to_day,
                        job_uuid=existing_uuid,
                        ch=ch_client,
                        account_id=account_id,
                        period_key=pkey,
                        timeout=180.0,
                    )
                    parsed = parse_sku_report_payload(data)
                    tuples = rows_to_clickhouse_tuples(parsed, run_id=run_id, account_id=account_id)
                    all_rows.extend(
                        dict(zip(RAW_OZON_SKU_AD_REPORTS_COLUMNS, t, strict=False)) for t in tuples
                    )
                if all_rows:
                    total_inserted = insert_rows(
                        ch_client,
                        "raw_ozon_sku_ad_reports",
                        RAW_OZON_SKU_AD_REPORTS_COLUMNS,
                        all_rows,
                    )
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "success",
            total_inserted,
            "ozon sku ad reports",
        )
        return {"status": "success", "rows": total_inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
        raise
