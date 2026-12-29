"""Ozon collection tasks."""

from __future__ import annotations

import contextlib
import json
import logging
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.chunking import date_chunks
from app.utils.collection import collect_snapshot, insert_rows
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
    parse_warehouses,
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
    "fulfillment_model",
]

RAW_OZON_WAREHOUSES_COLUMNS = [
    "run_id",
    "account_id",
    "warehouse_id",
    "name",
    "status",
    "is_rfbs",
    "fulfillment_model",
    "snapshot_ts",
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


def _collect_postings(
    account_id: str,
    from_ts: datetime | None = None,
    to_ts: datetime | None = None,
    *,
    task_name: str = "tasks.ozon_collect.ozon_postings_incremental",
    overlap_days: int | None = None,
    backfill_days: int | None = None,
) -> dict[str, Any]:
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
        ensure_marketplace_account_registered(ch_client, "ozon", account_id)
        effective_from = from_ts
        effective_to = to_ts or datetime.now(UTC)
        try:
            if effective_from is None:
                wm = get_watermark(ch_client, "ozon_postings", account_id)
                if overlap_days and overlap_days > 0:
                    wm = wm - timedelta(days=overlap_days)
                effective_from = wm
            records = ozon.postings_since(
                from_ts=effective_from,
                to_ts=effective_to,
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

            set_watermark(ch_client, "ozon_postings", account_id, effective_to)
            reset_rate_limit_budget(
                redis_client, marketplace="ozon", source="ozon_postings", account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "ozon postings collected",
                meta={"account_id": account_id, "source": "ozon_postings"},
            )
            return {"status": "success", "rows": inserted, "watermark": effective_to.isoformat()}
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 429:
                return handle_collector_rate_limit(
                    ch_client,
                    redis_client,
                    marketplace="ozon",
                    exc=exc,
                    task_name=task_name,
                    run_id=run_id,
                    started=started_at,
                    source="ozon_postings",
                    account_id=account_id,
                    total_inserted=0,
                    completed_from=None,
                    completed_to=None,
                    requested_from=(
                        effective_from.astimezone(OZON_TZ).date() if effective_from else None
                    ),
                    requested_to=effective_to.astimezone(OZON_TZ).date(),
                    watermark=False,
                    retry_kwargs={"account_id": account_id},
                    backfill_days=backfill_days,
                )
            if is_capability_error(exc):
                _log_capability_skip(ch_client, task_name, run_id, started_at, "postings", exc)
                return {"status": "skipped", "reason": "capability_unavailable"}
            log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
            raise
        except Exception as exc:
            if is_capability_error(exc):
                _log_capability_skip(ch_client, task_name, run_id, started_at, "postings", exc)
                return {"status": "skipped", "reason": "capability_unavailable"}
            log_task_run(ch_client, task_name, run_id, started_at, "failed", 0, str(exc))
            raise


@shared_task(name="tasks.ozon_collect.ozon_postings_incremental")
@credentials.marketplace_task("ozon")
def ozon_postings_incremental(
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(ch_client, "ozon", "orders")
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    from_ts = (
        datetime.combine(parsed_from, datetime.min.time(), tzinfo=OZON_TZ).astimezone(UTC)
        if parsed_from is not None
        else None
    )
    to_ts = (
        datetime.combine(parsed_to, datetime.max.time(), tzinfo=OZON_TZ).astimezone(UTC)
        if parsed_to is not None
        else None
    )
    try:
        return _collect_postings(
            account_id=account_id,
            task_name="tasks.ozon_collect.ozon_postings_incremental",
            from_ts=from_ts,
            to_ts=to_ts,
            overlap_days=cfg["overlap_days"],
        )
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


@shared_task(name="tasks.ozon_collect.ozon_postings_backfill_days")
@credentials.marketplace_task("ozon")
def ozon_postings_backfill_days(
    days: int = 14,
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    now_ts = datetime.now(UTC)
    if parsed_from is not None:
        end_d = parsed_to or now_ts.date()
        start_d = min(parsed_from, end_d)
        from_ts = datetime.combine(start_d, datetime.min.time(), tzinfo=UTC)
        to_ts = datetime.combine(end_d, datetime.max.time(), tzinfo=UTC)
        safe_days = max(1, (end_d - start_d).days + 1)
    else:
        safe_days = max(1, min(days, 730))
        from_ts = now_ts - timedelta(days=safe_days)
        to_ts = now_ts
    try:
        result = _collect_postings(
            account_id=account_id,
            from_ts=from_ts,
            to_ts=to_ts,
            task_name="tasks.ozon_collect.ozon_postings_backfill_days",
            backfill_days=safe_days,
        )
        result["days"] = safe_days
        if result.get("status") in {"success", "partial"}:
            trigger_post_backfill_rebuild(safe_days, get_redis_client(), start_day=from_ts.date())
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


def _ozon_account_has_orders_or_sales(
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
            " WHERE marketplace = 'ozon' AND account_id = {aid:String}"
            " AND day BETWEEN {d1:Date} AND {d2:Date}",
            parameters=params,
        ).result_rows
        if rows and int(rows[0][0] or 0) > 0:
            return True
    with contextlib.suppress(Exception):
        rows = ch_client.query(
            "SELECT count() FROM raw_ozon_postings"
            " WHERE account_id = {aid:String}"
            " AND toDate(created_at, 'Europe/Moscow') BETWEEN {d1:Date} AND {d2:Date}",
            parameters=params,
        ).result_rows
        if rows and int(rows[0][0] or 0) > 0:
            return True
    return False


def _collect_finance(
    account_id: str,
    from_day: date | None = None,
    to_day: date | None = None,
    *,
    task_name: str = "tasks.ozon_collect.ozon_finance_incremental",
    overlap_days: int | None = None,
    backfill_days: int | None = None,
) -> dict[str, Any]:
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
        ensure_marketplace_account_registered(ch_client, "ozon", account_id)
        today = _ozon_today()
        end_day = min(to_day or today, today)
        if from_day is None:
            wm = get_watermark(ch_client, "ozon_finance", account_id)
            lookback = overlap_days if overlap_days is not None else FINANCE_LOOKBACK_DAYS
            wm_start = wm.astimezone(OZON_TZ).date() - timedelta(days=lookback)
            start_day = min(
                max(wm_start, endpoints.FINANCE_ACCRUAL_EARLIEST_DAY),
                end_day,
            )
        else:
            start_day = min(max(from_day, endpoints.FINANCE_ACCRUAL_EARLIEST_DAY), end_day)

        read_rows = 0
        inserted = 0
        completed_from: date | None = None
        completed_to: date | None = None
        confirmed_empty_days: list[str] = []
        incomplete_day: str | None = None
        seen_accrual_ids: set[tuple[date, str]] = set()
        try:
            type_names = _accrual_type_names(ozon)
            day = start_day
            while day <= end_day:
                records = ozon.finance_accruals_for_day(day)
                read_rows += len(records)
                rows = parse_finance_accruals(
                    records, run_id=run_id, account_id=account_id, type_names=type_names
                )
                # Ozon repeats legitimate IDs on adjacent days. Identity is day + ID.
                # Reject only repeats within a day or records belonging to another day.
                valid_rows = []
                for row in rows:
                    stamp = row.get("operation_ts")
                    identity = str(row.get("operation_id") or row.get("accrual_id") or "")
                    observed_day = (
                        stamp.astimezone(OZON_TZ).date()
                        if stamp is not None and stamp.tzinfo is not None
                        else stamp.date()
                        if stamp is not None
                        else day
                    )
                    if observed_day != day or (day, identity) in seen_accrual_ids:
                        continue
                    if identity:
                        seen_accrual_ids.add((day, identity))
                    valid_rows.append(row)
                rows = valid_rows
                # Do not let a malformed record or a short insert advance the checkpoint.
                # Valid rows can still be retained; the next run re-reads this day.
                inserted_day = insert_rows(
                    ch_client,
                    "raw_ozon_finance_ops",
                    RAW_OZON_FINANCE_COLUMNS,
                    rows,
                )
                inserted += inserted_day
                if len(rows) != len(records) or inserted_day != len(rows):
                    incomplete_day = day.isoformat()
                    break
                from app.utils.ozon_accrual_refresh import reconcile_accrual_day

                def fetch_day_balance(d: date = day) -> Any:
                    return ozon.finance_balance(d, d)

                if not reconcile_accrual_day(
                    ch_client,
                    account_id=account_id,
                    day=day,
                    run_id=run_id,
                    records=records,
                    get_balance=fetch_day_balance,
                ):
                    incomplete_day = day.isoformat()
                    break
                if not records:
                    confirmed_empty_days.append(day.isoformat())
                if completed_from is None:
                    completed_from = day
                completed_to = day
                day += timedelta(days=1)

            rejected_rows = max(0, read_rows - inserted)
            ingestion_stats = {
                "read_rows": read_rows,
                "accepted_rows": inserted,
                "filtered_out": 0,
                "rejected": rejected_rows,
            }
            if incomplete_day is not None:
                reason = "all_rows_rejected_or_filtered" if inserted == 0 else "partial_finance_day"
                meta = {
                    "account_id": account_id,
                    "source": "ozon_finance",
                    "from_day": start_day.isoformat(),
                    "to_day": end_day.isoformat(),
                    "incomplete_day": incomplete_day,
                    "reason": reason,
                    "ingestion_stats": ingestion_stats,
                }
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    "partial",
                    inserted,
                    "Ozon finance day has rejected or unwritten records",
                    meta=meta,
                )
                return {"status": "partial", "rows": inserted, **meta}
            if inserted == 0:
                observe_empty_payload("ozon_finance")
                if _ozon_account_has_orders_or_sales(ch_client, account_id, start_day, end_day):
                    log_task_run(
                        ch_client,
                        task_name,
                        run_id,
                        started_at,
                        "partial",
                        0,
                        "ozon finance accruals returned 0 rows with existing orders/sales",
                        meta={
                            "account_id": account_id,
                            "source": "ozon_finance",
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

            # written once: watermarks share a second-precision updated_at, so several
            # writes per run would be ambiguous; re-reading after a failure is idempotent
            end_start = datetime.combine(end_day, datetime.min.time(), tzinfo=OZON_TZ)
            set_watermark(ch_client, "ozon_finance", account_id, end_start.astimezone(UTC))

            reset_rate_limit_budget(
                redis_client, marketplace="ozon", source="ozon_finance", account_id=account_id
            )
            log_task_run(
                ch_client,
                task_name,
                run_id,
                started_at,
                "success",
                inserted,
                "ozon finance accruals collected",
                meta={
                    "account_id": account_id,
                    "source": "ozon_finance",
                    "from_day": start_day.isoformat(),
                    "to_day": end_day.isoformat(),
                    "ingestion_stats": ingestion_stats,
                    "confirmed_empty_days": confirmed_empty_days,
                },
            )
            return {
                "status": "success",
                "rows": inserted,
                "from_day": start_day.isoformat(),
                "to_day": end_day.isoformat(),
                "ingestion_stats": ingestion_stats,
            }
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 429:
                return handle_collector_rate_limit(
                    ch_client,
                    redis_client,
                    marketplace="ozon",
                    exc=exc,
                    task_name=task_name,
                    run_id=run_id,
                    started=started_at,
                    source="ozon_finance",
                    account_id=account_id,
                    total_inserted=inserted,
                    completed_from=completed_from,
                    completed_to=completed_to,
                    requested_from=start_day,
                    requested_to=end_day,
                    watermark=True,
                    retry_kwargs={"account_id": account_id},
                    backfill_days=backfill_days,
                )
            if is_capability_error(exc):
                _log_capability_skip(ch_client, task_name, run_id, started_at, "finance", exc)
                return {"status": "skipped", "reason": "capability_unavailable"}
            log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
            raise
        except Exception as exc:
            if is_capability_error(exc):
                _log_capability_skip(ch_client, task_name, run_id, started_at, "finance", exc)
                return {"status": "skipped", "reason": "capability_unavailable"}
            log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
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
    from_day = _ozon_today() - timedelta(days=safe_days)
    try:
        result = _collect_finance_balance(account_id=account_id, from_day=from_day)
        result["days"] = safe_days
        if result.get("status") in {"success", "partial"}:
            trigger_post_backfill_rebuild(safe_days, get_redis_client(), start_day=from_day)
        return result
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


@shared_task(name="tasks.ozon_collect.ozon_finance_incremental")
@credentials.marketplace_task("ozon")
def ozon_finance_incremental(
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(
        ch_client,
        "ozon",
        "finance",
        default_history_days=90,
        default_overlap_days=FINANCE_LOOKBACK_DAYS,
    )
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    try:
        return _collect_finance(
            account_id=account_id,
            task_name="tasks.ozon_collect.ozon_finance_incremental",
            from_day=parsed_from,
            to_day=parsed_to,
            overlap_days=cfg["overlap_days"],
        )
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


@shared_task(name="tasks.ozon_collect.ozon_finance_backfill_days")
@credentials.marketplace_task("ozon")
def ozon_finance_backfill_days(
    days: int = 30,
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    today = _ozon_today()
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    end_day = parsed_to or today
    if parsed_from is not None:
        start_day = min(parsed_from, end_day)
        safe_days = max(1, (end_day - start_day).days + 1)
    else:
        safe_days = max(1, min(days, 730))
        start_day = end_day - timedelta(days=safe_days)
    try:
        result = _collect_finance(
            account_id=account_id,
            from_day=start_day,
            to_day=end_day,
            task_name="tasks.ozon_collect.ozon_finance_backfill_days",
            backfill_days=safe_days,
        )
        result["days"] = safe_days
        if result.get("status") in {"success", "partial"}:
            trigger_post_backfill_rebuild(safe_days, get_redis_client(), start_day=start_day)
        return result
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}


# -- Stocks tasks --


@shared_task(name="tasks.ozon_collect.ozon_stocks_snapshot")
@credentials.marketplace_task("ozon")
def ozon_stocks_snapshot(account_id: str = OZON_ACCOUNT_ID) -> dict[str, Any]:
    ch_client = get_ch_client()
    cfg = get_dataset_sync_settings(ch_client, "ozon", "stocks")
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    ensure_marketplace_account_registered(ch_client, "ozon", account_id)

    ozon = _ozon_client()
    if ozon is None:
        return {"status": "skipped", "reason": "missing Ozon credentials"}

    def _load_ozon_skus() -> list[int]:
        skus: list[int] = []
        try:
            rows = ch_client.query(
                "SELECT DISTINCT toUInt64OrZero(product_id) AS sku "
                "FROM dim_product FINAL "
                "WHERE marketplace = 'ozon' AND account_id = {aid:String} "
                "AND toUInt64OrZero(product_id) > 0",
                parameters={"aid": account_id},
            ).result_rows
            skus.extend(int(row[0]) for row in rows if row and int(row[0]) > 0)
        except Exception as exc:
            LOGGER.warning("ozon_sku_lookup_failed account_id=%s error=%s", account_id, exc)
        return skus

    def fetch() -> list[dict[str, Any]]:
        wh_rows: list[dict[str, Any]] = []
        warehouses_fn = getattr(ozon, "warehouses", None)
        warehouses_unavailable = False
        if callable(warehouses_fn):
            wh_records = warehouses_fn()
            warehouses_unavailable = bool(getattr(ozon, "last_warehouses_unavailable", False))
            if wh_records:
                wh_run_id, wh_snap = new_run_context()
                wh_rows = parse_warehouses(wh_records, wh_run_id, account_id, wh_snap)
                if wh_rows:
                    insert_rows(
                        ch_client, "raw_ozon_warehouses", RAW_OZON_WAREHOUSES_COLUMNS, wh_rows
                    )
        else:
            warehouses_unavailable = True

        active_wh = [wh for wh in wh_rows if wh.get("status") not in ("disabled", "archived")]
        fbs_rows: list[dict[str, Any]] = []
        use_v4_fallback = warehouses_unavailable
        if not warehouses_unavailable and active_wh:
            wh_stocks_fn = getattr(ozon, "warehouse_stocks", None)
            if callable(wh_stocks_fn):
                try:
                    for wh in active_wh:
                        for item in wh_stocks_fn(int(wh["warehouse_id"])):
                            if not isinstance(item, dict):
                                continue
                            fbs_rows.append(
                                {
                                    **item,
                                    "warehouse_id": item.get("warehouse_id") or wh["warehouse_id"],
                                    "warehouse_name": item.get("warehouse_name") or wh["name"],
                                    "fulfillment_model": wh["fulfillment_model"],
                                    "_source": "warehouse_stocks",
                                }
                            )
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in (403, 404):
                        raise
                    LOGGER.warning(
                        "ozon_warehouse_stocks_unavailable account_id=%s status=%s",
                        account_id,
                        exc.response.status_code,
                    )
                    fbs_rows = []
                    use_v4_fallback = True
            else:
                use_v4_fallback = True

        v4_items: list[dict[str, Any]] | None = None
        if use_v4_fallback:
            v4_items = ozon.stocks()

        catalog_skus = _load_ozon_skus()
        skus = list(catalog_skus)
        for row in fbs_rows:
            raw_sku = row.get("sku")
            if raw_sku is not None and str(raw_sku).isdigit():
                skus.append(int(str(raw_sku)))
        if not catalog_skus:
            if v4_items is None:
                v4_items = ozon.stocks()
            for item in v4_items:
                for stock in item.get("stocks") or []:
                    if isinstance(stock, dict) and str(stock.get("sku") or "").isdigit():
                        skus.append(int(stock["sku"]))
        skus = list(dict.fromkeys(s for s in skus if s > 0))

        fbo_ok = True
        try:
            fbo_rows = ozon.fbo_stocks(skus)
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError) and (
                exc.response.status_code == 429 or exc.response.is_server_error
            ):
                from common import ozon_jobs as jobs

                current_job = jobs._current.get()
                if current_job is not None:
                    current_job["fallback"] = True
                LOGGER.warning("ozon_fbo_analytics_fallback_v4 status=%s", exc.response.status_code)
                if v4_items is None:
                    v4_items = ozon.stocks()
                if not v4_items:
                    raise
                if use_v4_fallback:
                    return v4_items
                # Preserve per-warehouse FBS/rFBS. v4 may aggregate FBO warehouses.
                return fbs_rows + [
                    {**item, "stocks": [stock]}
                    for item in v4_items
                    for stock in item.get("stocks") or []
                    if isinstance(stock, dict) and str(stock.get("type")).lower() == "fbo"
                ]
            # FBO stocks need the analytics role; FBS stocks are still worth storing
            if not is_capability_error(exc):
                raise
            LOGGER.warning("ozon FBO stocks unavailable: %s", exc)
            fbo_rows = []
            fbo_ok = False

        if use_v4_fallback:
            filtered_v4: list[dict[str, Any]] = []
            for item in v4_items or []:
                if not fbo_ok:
                    filtered_v4.append(item)
                    continue
                stocks_list = item.get("stocks")
                if not isinstance(stocks_list, list):
                    continue
                non_fbo = [
                    s
                    for s in stocks_list
                    if isinstance(s, dict) and str(s.get("type") or "").lower() != "fbo"
                ]
                if non_fbo:
                    filtered_v4.append({**item, "stocks": non_fbo})
            return filtered_v4 + fbo_rows
        return fbs_rows + fbo_rows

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
    target_day: str | None = None,
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """Collect Performance API daily campaign stats (``target_day`` or the last days)."""
    task_name = "tasks.ozon_collect.ozon_ads_daily"
    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    if target_day is None and date_from is None and days is None:
        cfg = get_dataset_sync_settings(ch_client, "ozon", "ads")
        if not cfg["enabled"]:
            return {"status": "skipped", "reason": "disabled_in_sync_settings"}
        lookback_days = max(ADS_LOOKBACK_DAYS, cfg["overlap_days"])
    else:
        lookback_days = max(1, days or ADS_LOOKBACK_DAYS)
    ensure_marketplace_account_registered(ch_client, "ozon", account_id)

    performance = _ozon_performance_client()
    if performance is None:
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "skipped",
            0,
            "ozon ads disabled: missing OZON_PERF_CLIENT_ID / OZON_PERF_CLIENT_SECRET",
            meta={
                "account_id": account_id,
                "capability": "ads",
                "reason": "missing_performance_credentials",
            },
        )
        return {"status": "skipped", "reason": "missing_performance_credentials"}

    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    if target_day:
        from_day = to_day = date.fromisoformat(target_day)
    elif parsed_from is not None:
        to_day = parsed_to or (_ozon_today() - timedelta(days=1))
        from_day = min(parsed_from, to_day)
    else:
        # statistics of the last days are still adjusted by Ozon, so they are re-read
        to_day = _ozon_today() - timedelta(days=1)
        from_day = to_day - timedelta(days=lookback_days - 1)

    is_backfill = days is not None or date_from is not None
    redis_client = get_redis_client()
    try:
        with lock_scope(
            redis_client=redis_client,
            source="ozon_ads",
            account_id=account_id,
            ttl_seconds=900,
            auto_renew=True,
        ) as lock:
            ch_client = get_ch_client()
            try:
                inserted = 0
                for chunk_from, chunk_to in date_chunks(from_day, to_day, chunk_days=30):
                    lock.ensure_held()
                    records = performance.daily_stats(chunk_from, chunk_to)
                    if not records:
                        observe_empty_payload("ozon_ads")
                    rows = parse_ads_daily(records, run_id=run_id, account_id=account_id)
                    inserted += insert_rows(
                        ch_client, "raw_ozon_ads_daily", RAW_OZON_ADS_COLUMNS, rows
                    )
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    "success",
                    inserted,
                    "ozon ads daily",
                    meta={"account_id": account_id, "source": "ozon_ads"},
                )
                if is_backfill:
                    trigger_post_backfill_rebuild(
                        max(1, (to_day - from_day).days + 1),
                        redis_client,
                        start_day=from_day,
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
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    "failed",
                    0,
                    str(exc),
                    meta={"account_id": account_id},
                )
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
        now = datetime.now(UTC).replace(tzinfo=None)
        dim_cols = [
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
        dim_rows = [
            {
                "campaign_id": str(r["id"]),
                "marketplace": "ozon",
                "account_id": account_id,
                "title": str(r.get("title") or f"Ozon #{r['id']}"),
                "status": "active"
                if str(r.get("state") or "") == "CAMPAIGN_STATE_RUNNING"
                else "paused",
                "daily_budget": float(r["dailyBudget"]) / 1_000_000.0
                if r.get("dailyBudget") is not None
                else None,
                "current_cpm": None,
                "current_cpc": None,
                "created_at": now,
                "updated_at": now,
            }
            for r in records
            if r.get("id") is not None
        ]
        if dim_rows:
            insert_rows(ch_client, "dim_ad_campaign", dim_cols, dim_rows)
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
        prev = _ozon_today().replace(day=1) - timedelta(days=1)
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
        import hashlib
        from collections import Counter

        seen_realization_fp: Counter[str] = Counter()
        for item in items_list:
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
            # Order-independent deterministic UInt32 key so row insertion/reordering never
            # shifts row_number and duplicates totals in ReplacingMergeTree.
            fp_base = (
                f"{ozon_product_id}|{offer_id}|{seller_price:.2f}|{sale_qty}|"
                f"{sale_amount:.2f}|{return_qty}|{return_amount:.2f}"
            )
            occ = seen_realization_fp[fp_base]
            seen_realization_fp[fp_base] += 1
            stable_row_num = (
                int.from_bytes(hashlib.sha256(f"{fp_base}#{occ}".encode()).digest()[:4], "big") or 1
            )
            rows.append(
                {
                    "run_id": run_id,
                    "account_id": account_id,
                    "month": month_date,
                    "row_number": stable_row_num,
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
    target_day: str | None = None,
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_cis_buyouts_daily"
    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    if target_day is None and date_from is None and days is None:
        cfg = get_dataset_sync_settings(ch_client, "ozon", "cis_buyouts")
        if not cfg["enabled"]:
            return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    ensure_marketplace_account_registered(ch_client, "ozon", account_id)

    ozon = _ozon_client()
    if ozon is None:
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "skipped",
            0,
            "missing credentials",
            meta={"account_id": account_id},
        )
        return {"status": "skipped", "reason": "missing_credentials"}
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    if target_day:
        from_day = to_day = date.fromisoformat(target_day)
    elif parsed_from is not None:
        to_day = parsed_to or (_ozon_today() - timedelta(days=1))
        from_day = min(parsed_from, to_day)
    else:
        to_day = _ozon_today() - timedelta(days=1)
        from_day = to_day - timedelta(days=max(1, days or 14))
    is_backfill = days is not None or date_from is not None
    redis_client = get_redis_client()
    try:
        inserted = 0
        with (
            lock_scope(
                redis_client=redis_client,
                source="ozon_cis_buyouts_daily",
                account_id=account_id,
                ttl_seconds=600,
                auto_renew=True,
            ) as lock,
            ozon,
        ):
            for chunk_from, chunk_to in date_chunks(from_day, to_day, chunk_days=30):
                lock.ensure_held()
                payload = ozon.finance_buyouts(chunk_from, chunk_to)
                items = payload.get("products") or [] if isinstance(payload, dict) else []
                rows = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    posting_number = str(item.get("posting_number") or "")
                    sku = int(item.get("sku") or 0)
                    day_str = str(item.get("day") or item.get("date") or chunk_to.isoformat())[:10]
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
                inserted += insert_rows(
                    ch_client, "raw_ozon_cis_buyouts", RAW_OZON_CIS_BUYOUTS_COLUMNS, rows
                )
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "success",
            inserted,
            "ozon cis buyouts",
            meta={"account_id": account_id, "source": "ozon_cis_buyouts_daily"},
        )
        if is_backfill:
            trigger_post_backfill_rebuild(
                max(1, (to_day - from_day).days + 1),
                redis_client,
                start_day=from_day,
            )
        return {"status": "success", "rows": inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except Exception as exc:
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "failed",
            0,
            str(exc),
            meta={"account_id": account_id},
        )
        raise


@shared_task(name="tasks.ozon_collect.ozon_sku_ad_reports_daily")
@credentials.marketplace_task("ozon")
def ozon_sku_ad_reports_daily(
    target_day: str | None = None,
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    task_name = "tasks.ozon_collect.ozon_sku_ad_reports_daily"
    run_id, started_at = new_run_context()
    performance = _ozon_performance_client()
    ch_client = get_ch_client()
    redis_client = get_redis_client()
    if performance is None:
        log_task_run(ch_client, task_name, run_id, started_at, "skipped", 0, "missing credentials")
        return {"status": "skipped", "reason": "missing_performance_credentials"}
    parsed_from = parse_optional_date(date_from)
    parsed_to = parse_optional_date(date_to)
    if parsed_from is not None or parsed_to is not None:
        to_day = parsed_to or (_ozon_today() - timedelta(days=1))
        from_day = min(parsed_from or to_day, to_day)
    elif target_day:
        from_day = to_day = date.fromisoformat(target_day)
    else:
        to_day = _ozon_today() - timedelta(days=1)
        from_day = to_day - timedelta(days=max(1, days or ADS_LOOKBACK_DAYS) - 1)
    total_inserted = 0
    try:
        with (
            lock_scope(
                redis_client=redis_client,
                source="ozon_sku_ad_reports_daily",
                account_id=account_id,
                ttl_seconds=1800,
                auto_renew=True,
            ) as lock,
            performance,
        ):
            from common.ozon_jobs import managed

            if managed():
                from collectors.ozon.managed_performance import collect

                result = collect(
                    ch_client,
                    performance,
                    account_id,
                    from_day,
                    to_day,
                    run_id,
                    RAW_OZON_SKU_AD_REPORTS_COLUMNS,
                    lock,
                    lambda day: trigger_post_backfill_rebuild(1, redis_client, start_day=day),
                )
                log_task_run(
                    ch_client,
                    task_name,
                    run_id,
                    started_at,
                    result["status"],
                    result["rows"],
                    result["reason"] or "ozon sku ad reports",
                    meta={"account_id": account_id, "source": "ozon_sku_ad_reports_daily"},
                )
                return result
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
                    batch_rows = [
                        dict(zip(RAW_OZON_SKU_AD_REPORTS_COLUMNS, t, strict=False)) for t in tuples
                    ]
                    if batch_rows:
                        total_inserted += insert_rows(
                            ch_client,
                            "raw_ozon_sku_ad_reports",
                            RAW_OZON_SKU_AD_REPORTS_COLUMNS,
                            batch_rows,
                        )
        reset_rate_limit_budget(
            redis_client,
            marketplace="ozon",
            source="ozon_sku_ad_reports_daily",
            account_id=account_id,
        )
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "success",
            total_inserted,
            "ozon sku ad reports",
            meta={"account_id": account_id, "source": "ozon_sku_ad_reports_daily"},
        )
        return {"status": "success", "rows": total_inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="ozon",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source="ozon_sku_ad_reports_daily",
                account_id=account_id,
                total_inserted=total_inserted,
                completed_from=None,
                completed_to=None,
                requested_from=from_day,
                requested_to=to_day,
                watermark=False,
                retry_kwargs={"account_id": account_id},
            )
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "failed",
            total_inserted,
            str(exc),
            meta={"account_id": account_id, "source": "ozon_sku_ad_reports_daily"},
        )
        raise
    except Exception as exc:
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "failed",
            total_inserted,
            str(exc),
            meta={"account_id": account_id, "source": "ozon_sku_ad_reports_daily"},
        )
        raise


@shared_task(name="tasks.ozon_collect.recover")
def ozon_recover() -> None:
    from app.celery_app import celery_app
    from app.utils.ozon_dispatch import recover

    recover(celery_app)


@shared_task(name="tasks.ozon_collect.rebuild")
def ozon_rebuild(jid: str) -> None:
    from app.utils.ozon_dispatch import rebuild

    from common import ozon_jobs as jobs

    with jobs.transaction() as db:
        row = db.execute("SELECT reason FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row or row[0] != "rebuild_pending":
            return
    job = jobs.claim(jid, rebuilding=True)
    if job:
        rebuild(job)


@shared_task(name="tasks.ozon_collect.ozon_cpo_orders_daily")
@credentials.marketplace_task("ozon")
def ozon_cpo_orders_daily(
    account_id: str = OZON_ACCOUNT_ID,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    """Refresh both CPO order reports; store only complete paired daily snapshots."""
    from collectors.ozon.cpo_reports import fetch_cpo_report
    from common.ozon_cpo import cpo_daily_payloads, parse_cpo_day
    from common.ozon_jobs import Defer

    task_name = "tasks.ozon_collect.ozon_cpo_orders_daily"
    run_id, started_at = new_run_context()
    performance = _ozon_performance_client()
    if performance is None:
        return {"status": "skipped", "reason": "missing_performance_credentials"}
    ch_client = get_ch_client()
    redis_client = get_redis_client()
    stop = parse_optional_date(date_to) or (_ozon_today() - timedelta(days=1))
    start = parse_optional_date(date_from) or (stop - timedelta(days=2))
    if start > stop:
        raise ValueError("Invalid CPO collection period")
    inserted = 0
    completed_to: date | None = None
    try:
        # Same account lock as CPC reports: Ozon allows one generation at a time.
        with (
            lock_scope(
                redis_client=redis_client,
                source="ozon_sku_ad_reports_daily",
                account_id=account_id,
                ttl_seconds=1800,
                auto_renew=True,
            ) as lock,
            performance,
        ):
            window_start = start
            while window_start <= stop:
                window_end = min(stop, window_start + timedelta(days=29))
                reports = {}
                for scope in ("selected", "all"):
                    lock.ensure_held()
                    reports[scope] = fetch_cpo_report(
                        performance,
                        scope,
                        window_start,
                        window_end,
                        ch=ch_client,
                        account_id=account_id,
                    )
                day_payloads = cpo_daily_payloads(reports, window_start, window_end)
                rows = []
                for day, payload in day_payloads.items():
                    orders = parse_cpo_day(payload, day)
                    rows.append(
                        {
                            "run_id": run_id,
                            "account_id": account_id,
                            "day": day,
                            "row_count": len(orders),
                            "cost": sum((r["cost"] for r in orders), Decimal(0)),
                            "payload": json.dumps(payload, ensure_ascii=False),
                        }
                    )
                written = insert_rows(
                    ch_client,
                    "raw_ozon_cpo_daily",
                    ["run_id", "account_id", "day", "row_count", "cost", "payload"],
                    rows,
                )
                inserted += written
                if written != len(rows):
                    raise RuntimeError("Not all CPO daily snapshots were stored")
                completed_to = window_end
                window_start = window_end + timedelta(days=1)
        reset_rate_limit_budget(
            redis_client, marketplace="ozon", source=task_name, account_id=account_id
        )
        log_task_run(
            ch_client,
            task_name,
            run_id,
            started_at,
            "success",
            inserted,
            "Ozon CPO selected and all orders collected",
            meta={
                "account_id": account_id,
                "from_day": start.isoformat(),
                "to_day": stop.isoformat(),
            },
        )
        return {"status": "success", "rows": inserted}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            return handle_collector_rate_limit(
                ch_client,
                redis_client,
                marketplace="ozon",
                exc=exc,
                task_name=task_name,
                run_id=run_id,
                started=started_at,
                source=task_name,
                account_id=account_id,
                total_inserted=inserted,
                completed_from=start if completed_to else None,
                completed_to=completed_to,
                requested_from=start,
                requested_to=stop,
                watermark=False,
                retry_kwargs={"account_id": account_id},
            )
        log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
        raise
    except Defer:
        raise
    except Exception as exc:
        log_task_run(ch_client, task_name, run_id, started_at, "failed", inserted, str(exc))
        raise
