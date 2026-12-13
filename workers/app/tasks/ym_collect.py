"""Yandex Market Partner API collection and backfill tasks."""

from __future__ import annotations

import contextlib
import inspect
import os
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from app.celery_app import celery_app
from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.collection import insert_rows
from app.utils.locking import LockNotAcquiredError, lock_scope
from app.utils.metrics import observe_empty_payload
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context
from app.utils.sync_control import trigger_post_backfill_rebuild
from app.utils.watermarks import get_watermark, set_watermark

from collectors.common.retry import sleep_seconds
from collectors.ym.client import YmClient
from collectors.ym.errors import YmRateLimitError
from collectors.ym.parsers import (
    normalize_report_row,
    parse_offer_mappings,
    parse_order_statistics,
    parse_orders,
    parse_prices,
    parse_shows_boost,
    parse_shows_sales,
    parse_stocks,
    parse_tariff_quotes,
    parse_united_marketplace_services,
    parse_united_netting,
    parse_united_netting_bonuses,
)
from common.marketplace_credentials import ensure_ym_account_registered

LOGGER = structlog.get_logger(__name__)

YM_BUSINESS_ID = os.getenv("YM_BUSINESS_ID", "")
YM_CAMPAIGN_ID = os.getenv("YM_CAMPAIGN_ID", "")
YM_ACCOUNT_ID = os.getenv("YM_ACCOUNT_ID") or YM_CAMPAIGN_ID or "default"


def _business_id() -> str:
    return credentials.value("YM_BUSINESS_ID", YM_BUSINESS_ID)


def _campaign_id() -> str:
    return credentials.value("YM_CAMPAIGN_ID", YM_CAMPAIGN_ID)


def _account_id() -> str:
    return credentials.account_id("ym", YM_ACCOUNT_ID)


def _client() -> YmClient | None:
    key = credentials.value("YM_API_KEY")
    return YmClient(key) if key and _business_id() and _campaign_id() else None


def _with_product_ids(
    client: YmClient,
    records: list[dict[str, Any]],
    *,
    ch_client: Any = None,
    account_id: str | None = None,
) -> list[dict[str, Any]]:
    """Campaign APIs identify offers, while the catalogue owns marketSku."""
    resolved_account = account_id or _account_id()
    by_offer: dict[str, dict[str, Any]] = {}
    if ch_client is not None:
        rows = ch_client.query(
            "SELECT offer_id, market_sku, purchase_price FROM raw_ym_offer_mappings FINAL"
            " WHERE account_id = {aid:String}",
            parameters={"aid": resolved_account},
        ).result_rows
        by_offer = {
            str(r[0]): {
                "offer_id": str(r[0]),
                "market_sku": int(r[1] or 0),
                "purchase_price": float(r[2] or 0.0),
            }
            for r in rows
            if r[0]
        }
    if not by_offer:
        catalogue = parse_offer_mappings(
            client.offer_mappings(_business_id()), "", resolved_account
        )
        by_offer = {row["offer_id"]: row for row in catalogue}

    def enrich(row: dict[str, Any]) -> dict[str, Any]:
        row = dict(row)
        offer = str(row.get("offerId") or row.get("shopSku") or row.get("offer_id") or "")
        if offer in by_offer:
            card = by_offer[offer]
            if card["market_sku"]:
                row["marketSku"] = card["market_sku"]
            row["purchasePrice"] = {"value": card["purchase_price"]}
        for key in ("items", "initialItems", "offers"):
            if isinstance(row.get(key), list):
                row[key] = [enrich(item) for item in row[key]]
        return row

    return [enrich(row) for row in records]


REPORT_WINDOW_PAUSE_SECONDS = 65.0
_WINDOW_FLUSH_CTX: ContextVar[Any | None] = ContextVar("_ym_window_flush_ctx", default=None)


_DATASET_BY_SOURCE = {
    "ym_catalog": "catalog",
    "ym_prices": "prices",
    "ym_tariffs": "prices",
    "ym_stocks": "stocks",
    "ym_orders": "orders",
    "ym_order_stats": "orders",
    "ym_finance": "finance",
    "ym_ads": "ads",
    "ym_funnel": "funnel",
}


def _get_ym_sync_settings(ch: Any, source: str, organization_id: str = "default") -> dict[str, Any]:
    """Read dataset sync settings from sys_sync_settings with safe defaults."""
    defaults = {"enabled": True, "history_days": 30, "overlap_days": 2}
    dataset = _DATASET_BY_SOURCE.get(source, "")
    if not dataset or ch is None or not hasattr(ch, "query"):
        return defaults
    try:
        rows = ch.query(
            "SELECT enabled, history_days, overlap_days FROM sys_sync_settings FINAL"
            " WHERE organization_id = {oid:String} AND marketplace = 'ym' AND dataset = {ds:String}"
            " LIMIT 1",
            parameters={"oid": organization_id, "ds": dataset},
        ).result_rows
        if not rows:
            return defaults
        enabled_val, hist_val, overlap_val = rows[0]
        return {
            "enabled": bool(int(enabled_val)),
            "history_days": max(1, min(int(hist_val or 30), 365)),
            "overlap_days": max(0, min(int(overlap_val if overlap_val is not None else 3), 30)),
        }
    except Exception:
        return defaults


def _parse_optional_date(raw: str | date | None) -> date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(str(raw)[:10])


def _enrich_product_ids(
    client: YmClient,
    records: list[dict[str, Any]],
    *,
    ch_client: Any,
    account_id: str,
) -> list[dict[str, Any]]:
    params = inspect.signature(_with_product_ids).parameters
    if "ch_client" in params:
        return _with_product_ids(client, records, ch_client=ch_client, account_id=account_id)
    return _with_product_ids(client, records)


def _schedule_ym_retry(
    redis_client: Any,
    *,
    source: str,
    account_id: str,
    task_name: str,
    retry_after_seconds: int,
    kwargs: dict[str, Any] | None = None,
) -> bool:
    """Schedule a single delayed retry using a Redis dedup lock."""
    key = f"ratelimit:ym:{source}:{account_id}"
    try:
        acquired = redis_client.set(key, "1", nx=True, ex=max(1, int(retry_after_seconds)))
    except Exception:
        acquired = False
    if not acquired:
        return False
    try:
        celery_app.send_task(
            task_name,
            kwargs=kwargs or {},
            countdown=max(1, int(retry_after_seconds)),
        )
        return True
    except Exception:
        return False


def _handle_ym_rate_limit(
    ch: Any,
    redis_client: Any,
    *,
    exc: YmRateLimitError,
    task_name: str,
    run_id: str,
    started: datetime,
    source: str,
    account_id: str,
    total_inserted: int,
    completed_from: date | None,
    completed_to: date | None,
    requested_from: date | None,
    requested_to: date | None,
    watermark: bool = False,
    retry_kwargs: dict[str, Any] | None = None,
    backfill_days: int | None = None,
) -> dict[str, Any]:
    status = "partial" if completed_to is not None else "rate_limited"
    if watermark and completed_to is not None:
        wm_ts = datetime.combine(completed_to, datetime.max.time(), tzinfo=UTC)
        set_watermark(ch, source, account_id, wm_ts)
    effective_kwargs = dict(retry_kwargs or {})
    if completed_to is not None and requested_to is not None and completed_to < requested_to:
        next_from = (completed_to + timedelta(days=1)).isoformat()
        effective_kwargs.setdefault("date_from", next_from)
        effective_kwargs.setdefault("date_to", requested_to.isoformat())
        with contextlib.suppress(Exception):
            redis_client.set(
                f"ym:backfill:progress:{source}:{account_id}",
                completed_to.isoformat(),
                ex=3600,
            )
    elif requested_from is not None and requested_to is not None:
        effective_kwargs.setdefault("date_from", requested_from.isoformat())
        effective_kwargs.setdefault("date_to", requested_to.isoformat())
    if backfill_days is not None:
        effective_kwargs.setdefault("days", backfill_days)
    _schedule_ym_retry(
        redis_client,
        source=source,
        account_id=account_id,
        task_name=task_name,
        retry_after_seconds=exc.retry_after_seconds,
        kwargs=effective_kwargs,
    )
    meta = {
        "account_id": account_id,
        "source": source,
        "reason": "rate_limited_420",
        "endpoint": exc.endpoint,
        "retry_after_seconds": exc.retry_after_seconds,
        "next_retry_at": exc.next_retry_at.isoformat(),
        "completed_from": completed_from.isoformat() if completed_from else None,
        "completed_to": completed_to.isoformat() if completed_to else None,
        "requested_from": requested_from.isoformat() if requested_from else None,
        "requested_to": requested_to.isoformat() if requested_to else None,
        "rows": total_inserted,
    }
    log_task_run(
        ch,
        task_name,
        run_id,
        started,
        status,
        total_inserted,
        str(exc),
        meta=meta,
    )
    return {
        "status": status,
        "reason": "rate_limited_420",
        "endpoint": exc.endpoint,
        "rows": total_inserted,
        "retry_after_seconds": exc.retry_after_seconds,
        "next_retry_at": exc.next_retry_at.isoformat(),
        "run_id": run_id,
    }


def _collect(
    name: str,
    source: str,
    table: str,
    columns: list[str],
    fetch: Any,
    parse: Any,
    *,
    account_id: str | None = None,
    watermark: bool = False,
    backfill_days: int | None = None,
) -> dict[str, Any]:
    resolved_account = account_id or _account_id()
    task_name = f"tasks.ym_collect.{name}"
    run_id, started = new_run_context()
    client = _client()
    if client is None:
        missing = [
            k
            for k in ("YM_API_KEY", "YM_BUSINESS_ID", "YM_CAMPAIGN_ID")
            if not credentials.value(k)
        ]
        return {
            "status": "skipped",
            "reason": (
                f"Яндекс Маркет (ym): не заданы обязательные параметры ({', '.join(missing)})"
            ),
        }
    ch = get_ch_client()
    redis_client = get_redis_client()
    if watermark:
        sync_cfg = _get_ym_sync_settings(ch, source)
        if not sync_cfg["enabled"]:
            client.close()
            return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    with contextlib.suppress(Exception):
        ensure_ym_account_registered(ch, resolved_account)

    state: dict[str, Any] = {
        "total_inserted": 0,
        "completed_from": None,
        "completed_to": None,
        "requested_from": None,
        "requested_to": None,
        "flushed": False,
    }
    try:
        with lock_scope(
            redis_client,
            source=source,
            account_id=resolved_account,
            ttl_seconds=1800,
            auto_renew=True,
        ) as lock:
            now = datetime.now(UTC)

            def flush_window(
                window_records: list[dict[str, Any]],
                win_start: date | None = None,
                win_end: date | None = None,
                req_start: date | None = None,
                req_end: date | None = None,
            ) -> int:
                state["flushed"] = True
                if req_start is not None and state["requested_from"] is None:
                    state["requested_from"] = req_start
                if req_end is not None:
                    state["requested_to"] = req_end
                lock.ensure_held()
                enriched = window_records
                if table not in {
                    "raw_ym_campaigns",
                    "dim_ad_campaign",
                    "raw_ym_offer_mappings",
                    "raw_ym_tariff_quotes",
                    "raw_ym_marketplace_services",
                }:
                    enriched = _enrich_product_ids(
                        client, enriched, ch_client=ch, account_id=resolved_account
                    )
                rows = parse(enriched, run_id=run_id, account_id=resolved_account)
                inserted = insert_rows(ch, table, columns, rows) if rows else 0
                lock.ensure_held()
                state["total_inserted"] += inserted
                if win_start is not None and state["completed_from"] is None:
                    state["completed_from"] = win_start
                if win_end is not None:
                    state["completed_to"] = win_end
                return inserted

            token = _WINDOW_FLUSH_CTX.set(flush_window)
            try:
                records = fetch(client, now)
            finally:
                _WINDOW_FLUSH_CTX.reset(token)

            lock.ensure_held()
            if not state["flushed"]:
                if table not in {
                    "raw_ym_campaigns",
                    "dim_ad_campaign",
                    "raw_ym_offer_mappings",
                    "raw_ym_tariff_quotes",
                    "raw_ym_marketplace_services",
                }:
                    records = _enrich_product_ids(
                        client, records, ch_client=ch, account_id=resolved_account
                    )
                rows = parse(records, run_id=run_id, account_id=resolved_account)
                if not rows:
                    observe_empty_payload(source)
                state["total_inserted"] = insert_rows(ch, table, columns, rows)
                lock.ensure_held()
            elif state["total_inserted"] == 0:
                observe_empty_payload(source)
            if watermark:
                set_watermark(ch, source, resolved_account, now)
        with contextlib.suppress(Exception):
            redis_client.delete(f"ym:backfill:progress:{source}:{resolved_account}")
        inserted = int(state["total_inserted"])
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "success",
            inserted,
            f"{source} collected",
            meta={"account_id": resolved_account, "published": False, "rows": inserted},
        )
        return {"status": "success", "rows": inserted, "run_id": run_id}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except YmRateLimitError as exc:
        return _handle_ym_rate_limit(
            ch,
            redis_client,
            exc=exc,
            task_name=task_name,
            run_id=run_id,
            started=started,
            source=source,
            account_id=resolved_account,
            total_inserted=int(state["total_inserted"]),
            completed_from=state["completed_from"],
            completed_to=state["completed_to"],
            requested_from=state["requested_from"],
            requested_to=state["requested_to"],
            watermark=watermark,
            backfill_days=backfill_days,
        )
    except Exception as exc:
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "failed",
            int(state["total_inserted"]),
            str(exc),
            meta={"account_id": resolved_account, "source": source},
        )
        raise
    finally:
        client.close()


ORDER_COLUMNS = [
    "run_id",
    "account_id",
    "order_id",
    "offer_id",
    "product_id",
    "status",
    "substatus",
    "created_at",
    "updated_at",
    "qty",
    "buyer_price",
    "seller_price",
    "subsidy",
    "payload",
    "ingested_at",
]
STATS_COLUMNS = [
    "run_id",
    "account_id",
    "order_id",
    "offer_id",
    "product_id",
    "status",
    "created_at",
    "updated_at",
    "qty",
    "buyer_price",
    "cashback",
    "marketplace_discount",
    "cofinance_value",
    "fee",
    "acquiring",
    "logistics",
    "payload",
    "ingested_at",
]
STOCK_COLUMNS = [
    "run_id",
    "account_id",
    "offer_id",
    "product_id",
    "warehouse_id",
    "warehouse_name",
    "stock_fit",
    "stock_freeze",
    "snapshot_ts",
    "payload",
]
PRICE_COLUMNS = [
    "run_id",
    "account_id",
    "offer_id",
    "product_id",
    "list_price",
    "seller_price",
    "cofinance_price",
    "purchase_price",
    "buyer_price",
    "commission_pct",
    "logistics_rub",
    "acquiring_rub",
    "snapshot_ts",
    "payload",
]
OFFER_MAPPING_COLUMNS = [
    "run_id",
    "account_id",
    "offer_id",
    "market_sku",
    "name",
    "pictures",
    "purchase_price",
    "payload",
    "ingested_at",
]
FUNNEL_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    "offer_id",
    "product_id",
    "shows",
    "clicks",
    "to_cart",
    "orders",
    "revenue",
    "ingested_at",
]
ADS_COLUMNS = [
    "run_id",
    "account_id",
    "day",
    "campaign_id",
    "offer_id",
    "product_id",
    "impressions",
    "clicks",
    "cost",
    "orders",
    "revenue",
    "cost_cash_rub",
    "cost_bonuses",
    "bonus_accrued",
    "bonus_compensated",
    "promo_type",
    "order_id",
    "ingested_at",
]
FINANCE_COLUMNS = [
    "run_id",
    "account_id",
    "transaction_id",
    "event_date",
    "order_id",
    "offer_id",
    "transaction_type",
    "service_type",
    "transaction_source",
    "payment_status",
    "bonus_account_year_month",
    "service_name",
    "amount",
    "payout",
    "payload",
    "ingested_at",
]
NETTING_BONUSES_COLUMNS = [
    "run_id",
    "account_id",
    "transaction_id",
    "event_date",
    "order_id",
    "offer_id",
    "transaction_type",
    "transaction_source",
    "payment_status",
    "bonus_status",
    "bonus_account_year_month",
    "service_name",
    "amount",
    "payload",
    "ingested_at",
]
MARKETPLACE_SERVICES_COLUMNS = [
    "run_id",
    "account_id",
    "service_row_id",
    "service_sheet",
    "service_category",
    "event_date",
    "order_id",
    "offer_id",
    "campaign_id",
    "cost_after_netting",
    "netted_bonuses",
    "promo_bonuses",
    "loyalty_discount",
    "cost_before_netting",
    "record_type",
    "payload",
    "ingested_at",
]


def _campaign_business_id(campaign: dict[str, Any]) -> int | None:
    business = campaign.get("business")
    value = business.get("id") if isinstance(business, dict) else campaign.get("businessId")
    try:
        return int(value) if value is not None else None
    except TypeError, ValueError:
        return None


def _dates(from_value: Any, to_value: Any) -> tuple[date, date]:
    end = datetime.now(UTC).date()
    start = (
        from_value.astimezone(UTC).date()
        if isinstance(from_value, datetime)
        else end - timedelta(days=1)
    )
    return start, end


def _orders(
    days: int,
    *,
    recent: bool = False,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
) -> dict[str, Any]:
    safe = max(1, min(days, 365))
    run_id, started = new_run_context()
    client = _client()
    if client is None:
        missing = [
            k
            for k in ("YM_API_KEY", "YM_BUSINESS_ID", "YM_CAMPAIGN_ID")
            if not credentials.value(k)
        ]
        return {
            "status": "skipped",
            "reason": (
                f"Яндекс Маркет (ym): не заданы обязательные параметры ({', '.join(missing)})"
            ),
        }
    ch = get_ch_client()
    redis_client = get_redis_client()
    resolved_account = _account_id()
    source = "ym_orders"
    sync_cfg = _get_ym_sync_settings(ch, source)
    if recent and not sync_cfg["enabled"]:
        client.close()
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    with contextlib.suppress(Exception):
        ensure_ym_account_registered(ch, resolved_account)
    task_name = (
        "tasks.ym_collect.ym_orders_recent"
        if recent
        else "tasks.ym_collect.ym_orders_backfill_days"
    )
    total_inserted = 0
    completed_from: date | None = None
    completed_to: date | None = None
    requested_from: date | None = None
    requested_to: date | None = None
    try:
        with lock_scope(
            redis_client,
            source=source,
            account_id=resolved_account,
            ttl_seconds=1800,
            auto_renew=True,
        ) as lock:
            now = datetime.now(UTC)
            explicit_from = _parse_optional_date(date_from)
            explicit_to = _parse_optional_date(date_to)
            end_limit = min(explicit_to, now.date()) if explicit_to else now.date()
            if explicit_from is not None:
                start = explicit_from
            elif recent:
                wm = get_watermark(
                    ch, source, resolved_account, initial_days=sync_cfg["history_days"]
                )
                start = (wm - timedelta(days=sync_cfg["overlap_days"])).date()
            else:
                start = now.date() - timedelta(days=safe)
            start = max(date(2022, 1, 1), min(start, end_limit))
            requested_from = start
            requested_to = end_limit
            win_start = start
            while win_start <= end_limit:
                win_end = min(win_start + timedelta(days=29), end_limit)
                records = client.orders(
                    _business_id(),
                    win_start,
                    win_end,
                    updated=recent,
                    campaign_id=_campaign_id(),
                )
                lock.ensure_held()
                records = [
                    r for r in records if str(r.get("campaignId", _campaign_id())) == _campaign_id()
                ]
                records = _with_product_ids(
                    client, records, ch_client=ch, account_id=resolved_account
                )
                rows = parse_orders(records, run_id=run_id, account_id=resolved_account)
                if rows:
                    total_inserted += insert_rows(ch, "raw_ym_orders", ORDER_COLUMNS, rows)
                    delivered = [row for row in rows if row["status"] == "DELIVERED"]
                    if delivered:
                        insert_rows(ch, "raw_ym_delivered_snapshots", ORDER_COLUMNS, delivered)
                lock.ensure_held()
                if completed_from is None:
                    completed_from = win_start
                completed_to = win_end
                win_start = win_end + timedelta(days=1)
            if recent:
                set_watermark(ch, source, resolved_account, now)
        with contextlib.suppress(Exception):
            redis_client.delete(f"ym:backfill:progress:{source}:{resolved_account}")
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "success",
            total_inserted,
            "ym orders collected",
            meta={
                "account_id": resolved_account,
                "from": start.isoformat(),
                "to": now.date().isoformat(),
                "published": False,
                "rows": total_inserted,
            },
        )
        return {"status": "success", "rows": total_inserted, "days": safe, "run_id": run_id}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except YmRateLimitError as exc:
        return _handle_ym_rate_limit(
            ch,
            redis_client,
            exc=exc,
            task_name=task_name,
            run_id=run_id,
            started=started,
            source=source,
            account_id=resolved_account,
            total_inserted=total_inserted,
            completed_from=completed_from,
            completed_to=completed_to,
            requested_from=requested_from,
            requested_to=requested_to,
            watermark=recent,
            retry_kwargs=None if recent else {"days": safe},
            backfill_days=None if recent else safe,
        )
    except Exception as exc:
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "failed",
            total_inserted,
            str(exc),
            meta={"account_id": resolved_account, "source": source},
        )
        raise
    finally:
        client.close()


def _resolve_backfill_start_day(days: int, date_from: str | None, date_to: str | None) -> date:
    parsed_from = _parse_optional_date(date_from)
    if parsed_from is not None:
        parsed_to = _parse_optional_date(date_to)
        return min(parsed_from, parsed_to) if parsed_to is not None else parsed_from
    return datetime.now(ZoneInfo("Europe/Moscow")).date() - timedelta(
        days=max(1, min(days, 365)) - 1
    )


@shared_task(name="tasks.ym_collect.ym_orders_recent")
@credentials.marketplace_task("ym")
def ym_orders_recent() -> dict[str, Any]:
    return _orders(30, recent=True)


@shared_task(name="tasks.ym_collect.ym_orders_backfill_days")
@credentials.marketplace_task("ym")
def ym_orders_backfill_days(
    days: int = 14, date_from: str | None = None, date_to: str | None = None
) -> dict[str, Any]:
    orders = _orders(days, date_from=date_from, date_to=date_to)
    if orders.get("status") != "success":
        return orders
    stats = _order_stats(days, recent=False, date_from=date_from, date_to=date_to)
    trigger_post_backfill_rebuild(
        days,
        get_redis_client(),
        start_day=_resolve_backfill_start_day(days, date_from, date_to),
    )
    return {**orders, "stats_rows": stats.get("rows", 0), "stats_status": stats.get("status")}


def _order_stats(
    days: int,
    *,
    recent: bool,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
) -> dict[str, Any]:
    def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        flush = _WINDOW_FLUSH_CTX.get()
        explicit_from = _parse_optional_date(date_from)
        explicit_to = _parse_optional_date(date_to)
        end_dt = (
            datetime.combine(min(explicit_to, now.date()), datetime.max.time(), tzinfo=UTC)
            if explicit_to
            else now
        )
        if explicit_from is not None:
            start = datetime.combine(explicit_from, datetime.min.time(), tzinfo=UTC)
        elif recent:
            ch = get_ch_client()
            sync_cfg = _get_ym_sync_settings(ch, "ym_order_stats")
            wm = get_watermark(
                ch,
                "ym_order_stats",
                _account_id(),
                initial_days=max(days, sync_cfg["history_days"]),
            )
            start = wm - timedelta(days=sync_cfg["overlap_days"])
        else:
            start = now - timedelta(days=max(1, min(days, 365)))
        start = min(start, end_dt)
        req_start = start.date()
        req_end = end_dt.date()
        while start <= end_dt:
            end = min(start + timedelta(days=29), end_dt)
            win_records = client.stats_orders(_campaign_id(), start, end)
            if flush is not None:
                flush(win_records, start.date(), end.date(), req_start, req_end)
            else:
                records.extend(win_records)
            start = end + timedelta(days=1)
        return records

    return _collect(
        "ym_order_stats_recent" if recent else "ym_order_stats_backfill_days",
        "ym_order_stats",
        "raw_ym_order_stats",
        STATS_COLUMNS,
        fetch,
        parse_order_statistics,
        watermark=recent,
    )


@shared_task(name="tasks.ym_collect.ym_order_stats_recent")
@credentials.marketplace_task("ym")
def ym_order_stats_recent() -> dict[str, Any]:
    return _order_stats(60, recent=True)


@shared_task(name="tasks.ym_collect.ym_order_stats_backfill_days")
@credentials.marketplace_task("ym")
def ym_order_stats_backfill_days(
    days: int = 14, date_from: str | None = None, date_to: str | None = None
) -> dict[str, Any]:
    res = _order_stats(days, recent=False, date_from=date_from, date_to=date_to)
    if res.get("status") in {"success", "partial"}:
        trigger_post_backfill_rebuild(
            days,
            get_redis_client(),
            start_day=_resolve_backfill_start_day(days, date_from, date_to),
        )
    return res


@shared_task(name="tasks.ym_collect.ym_tariff_quotes_snapshot")
@credentials.marketplace_task("ym")
def ym_tariff_quotes_snapshot() -> dict[str, Any]:
    def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
        mappings = client.offer_mappings(_business_id())
        prices = {str(row.get("offerId") or ""): row for row in client.offer_prices(_campaign_id())}
        requests: list[tuple[str, dict[str, Any]]] = []
        for mapping in mappings:
            offer = mapping.get("offer") or {}
            if not isinstance(offer, dict):
                continue
            offer_id = str(offer.get("offerId") or "")
            price = (prices.get(offer_id) or {}).get("price") or {}
            dimensions = offer.get("weightDimensions") or {}
            category = offer.get("marketCategoryId") or (mapping.get("mapping") or {}).get(
                "marketCategoryId"
            )
            if not offer_id or not isinstance(price, dict):
                continue
            dims = dimensions if isinstance(dimensions, dict) else {}
            defaults = {"length": 30.0, "width": 20.0, "height": 10.0, "weight": 1.0}
            values = {
                key: (
                    float(dims[key])
                    if isinstance(dims.get(key), (int, float)) and dims[key] > 0
                    else defaults[key]
                )
                for key in ("length", "width", "height", "weight")
            }
            if not category or not price.get("value"):
                continue
            requests.append(
                (offer_id, {"categoryId": int(category), "price": price["value"], **values})
            )
        result: list[dict[str, Any]] = []
        for offset in range(0, len(requests), 200):
            batch = requests[offset : offset + 200]
            quotes = client.calculate_tariffs(_campaign_id(), [entry for _, entry in batch])
            result.extend(
                {**quote, "_offerId": offer_id, "_price": entry["price"]}
                for (offer_id, entry), quote in zip(batch, quotes, strict=True)
            )
        return result

    return _collect(
        "ym_tariff_quotes_snapshot",
        "ym_tariffs",
        "raw_ym_tariff_quotes",
        [
            "run_id",
            "account_id",
            "offer_id",
            "price",
            "fee",
            "acquiring",
            "logistics",
            "payload",
            "snapshot_ts",
        ],
        fetch,
        parse_tariff_quotes,
    )


@shared_task(name="tasks.ym_collect.ym_stocks_snapshot")
@credentials.marketplace_task("ym")
def ym_stocks_snapshot() -> dict[str, Any]:
    return _collect(
        "ym_stocks_snapshot",
        "ym_stocks",
        "raw_ym_stocks",
        STOCK_COLUMNS,
        lambda c, _: (
            c.partner_stocks(_business_id(), _campaign_id())
            if os.getenv("YM_STOCK_MODE", "grouped") == "partner"
            else _campaign_rows(c, lambda campaign_id: c.stocks(campaign_id))
        ),
        lambda r, **kw: parse_stocks(r, snapshot_ts=datetime.now(UTC), **kw),
    )


@shared_task(name="tasks.ym_collect.ym_prices_snapshot")
@credentials.marketplace_task("ym")
def ym_prices_snapshot() -> dict[str, Any]:
    return _collect(
        "ym_prices_snapshot",
        "ym_prices",
        "raw_ym_prices",
        PRICE_COLUMNS,
        lambda c, _: c.offer_prices(_campaign_id()),
        lambda r, **kw: parse_prices(r, snapshot_ts=datetime.now(UTC), **kw),
    )


@shared_task(name="tasks.ym_collect.ym_offer_mappings_snapshot")
@credentials.marketplace_task("ym")
def ym_offer_mappings_snapshot() -> dict[str, Any]:
    return _collect(
        "ym_offer_mappings_snapshot",
        "ym_catalog",
        "raw_ym_offer_mappings",
        OFFER_MAPPING_COLUMNS,
        lambda c, _: c.offer_mappings(_business_id()),
        parse_offer_mappings,
    )


def _campaign_rows(client: YmClient, fetch: Any) -> list[dict[str, Any]]:
    if _campaign_id():
        campaigns = [_campaign_id()]
    else:
        campaigns = [
            str(row["id"])
            for row in client.campaigns()
            if row.get("id") is not None
            and _campaign_business_id(row) in {None, int(_business_id())}
        ]
    rows: list[dict[str, Any]] = []
    for campaign_id in campaigns:
        rows.extend({**row, "_campaignId": campaign_id} for row in fetch(campaign_id))
    return rows


def _normalize_campaign_id(val: Any) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return s
    try:
        dec = Decimal(s)
        if dec.is_finite() and dec == dec.to_integral_value():
            return str(int(dec))
    except InvalidOperation, ValueError:
        pass
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s


def _row_matches_campaign(row: dict[str, Any], target_cid: str) -> bool:
    for key in ("partnerId", "campaignId", "saleCampaignId", "SALE_CAMPAIGN_ID", "ID магазинов"):
        raw = row.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        parts = [cid for p in str(raw).split(",") if (cid := _normalize_campaign_id(p))]
        if parts:
            return _normalize_campaign_id(target_cid) in parts
    return True


def _collect_report(
    name: str,
    report_type: str,
    days: int,
    table: str,
    columns: list[str],
    parser: Any,
    *,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
) -> dict[str, Any]:
    safe = max(1, min(days, 730))
    parse_stats: dict[str, Any] = {"bonus_rows": 0, "min_event_date": None}

    def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
        allow_business_wide = os.getenv("YM_ALLOW_BUSINESS_WIDE_ADS", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        shops: list[dict[str, Any]] = []
        primary_shop_id = _campaign_id()
        if report_type == "shows-boost":
            shops = [
                r for r in client.campaigns() if _campaign_business_id(r) == int(_business_id())
            ]
            if (len(shops) != 1 or str(shops[0].get("id")) != _campaign_id()) and (
                not allow_business_wide or len(shops) == 0
            ):
                raise ValueError(
                    "shows-boost report is business-wide; "
                    "cannot attribute it to one of multiple shops"
                )
            shop_ids = [int(s["id"]) for s in shops if s.get("id") is not None]
            if shop_ids:
                primary_shop_id = str(min(shop_ids))
        source = f"ym_{name.split('_')[1]}"
        explicit_from = _parse_optional_date(date_from)
        explicit_to = _parse_optional_date(date_to)
        end_limit = min(explicit_to, now.date()) if explicit_to else now.date()
        if explicit_from is not None:
            start = explicit_from
        elif name.endswith("recent"):
            ch = get_ch_client()
            sync_cfg = _get_ym_sync_settings(ch, source)
            wm = get_watermark(
                ch, source, _account_id(), initial_days=max(safe, sync_cfg["history_days"])
            )
            start = (wm - timedelta(days=sync_cfg["overlap_days"])).date()
        else:
            start = (now - timedelta(days=safe)).date()
        start = max(date(2022, 1, 1), min(start, end_limit))
        req_start = start
        req_end = end_limit
        flush = _WINDOW_FLUSH_CTX.get()
        result: list[dict[str, Any]] = []
        window_index = 0
        while start <= end_limit:
            if window_index > 0 and flush is not None and REPORT_WINDOW_PAUSE_SECONDS > 0:
                sleep_seconds(REPORT_WINDOW_PAUSE_SECONDS)
            end = min(start + timedelta(days=29), end_limit)
            body: dict[str, Any] = {"dateFrom": start.isoformat(), "dateTo": end.isoformat()}
            if report_type in {"united-netting", "shows-boost"}:
                body["businessId"] = int(_business_id())
            else:
                body["campaignId"] = int(_campaign_id())
            if report_type == "united-netting":
                body["campaignIds"] = [int(_campaign_id())]
            if report_type == "shows-boost":
                body["attributionType"] = "CLICKS"
            if report_type == "shows-sales":
                body["grouping"] = "OFFERS"
            report_rows = [
                normalize_report_row(r) for r in client.generate_and_fetch_report(report_type, body)
            ]
            if report_type == "shows-boost" and allow_business_wide and len(shops) > 1:
                win_records = []
                for row in report_rows:
                    explicit_cid = (
                        row.get("SALE_CAMPAIGN_ID")
                        or row.get("saleCampaignId")
                        or row.get("partnerId")
                        or row.get("campaignId")
                    )
                    if explicit_cid is not None and str(explicit_cid).strip() != "":
                        if _normalize_campaign_id(explicit_cid) == _normalize_campaign_id(
                            _campaign_id()
                        ):
                            win_records.append({**row, "_campaignId": _campaign_id()})
                    elif _campaign_id() == primary_shop_id:
                        win_records.append({**row, "_campaignId": _campaign_id()})
            else:
                target_cid = _campaign_id()
                win_records = [
                    {**row, "_campaignId": target_cid}
                    for row in report_rows
                    if _row_matches_campaign(row, target_cid)
                ]
                if report_rows and not win_records:
                    LOGGER.warning(
                        "ym_report_all_rows_filtered_by_campaign",
                        report_type=report_type,
                        campaign_id=target_cid,
                        rows_before_filter=len(report_rows),
                        rows_after_filter=0,
                    )
            if flush is not None:
                flush(win_records, start, end, req_start, req_end)
            else:
                result.extend(win_records)
            window_index += 1
            start = end + timedelta(days=1)
        return result

    def parse(
        records: list[dict[str, Any]], *, run_id: str, account_id: str
    ) -> list[dict[str, Any]]:
        parsed = parser(records, run_id=run_id, account_id=account_id)
        if table == "raw_ym_finance":
            for r in parsed:
                ev = r.get("day")
                if isinstance(ev, date) and (
                    parse_stats["min_event_date"] is None or ev < parse_stats["min_event_date"]
                ):
                    parse_stats["min_event_date"] = ev
            if report_type == "united-netting":
                bonus_rows = parse_united_netting_bonuses(
                    records, run_id=run_id, account_id=account_id
                )
                if bonus_rows:
                    for br in bonus_rows:
                        ev = br.get("event_date")
                        if isinstance(ev, date) and (
                            parse_stats["min_event_date"] is None
                            or ev < parse_stats["min_event_date"]
                        ):
                            parse_stats["min_event_date"] = ev
                    try:
                        inserted_bonuses = insert_rows(
                            get_ch_client(),
                            "raw_ym_netting_bonuses",
                            NETTING_BONUSES_COLUMNS,
                            bonus_rows,
                        )
                        parse_stats["bonus_rows"] += int(inserted_bonuses or 0)
                    except Exception:
                        LOGGER.warning(
                            "ym_netting_bonuses_insert_failed",
                            account_id=account_id,
                            rows=len(bonus_rows),
                            exc_info=True,
                        )
            return [
                {
                    "run_id": run_id,
                    "account_id": account_id,
                    "transaction_id": row.get("transaction_id", ""),
                    "event_date": row["day"],
                    "order_id": row.get("order_id"),
                    "offer_id": row.get("offer_id", ""),
                    "transaction_type": str(row.get("transaction_type") or "accrual"),
                    "service_type": str(row.get("service_type") or ""),
                    "transaction_source": str(row.get("transaction_source") or ""),
                    "payment_status": str(row.get("payment_status") or ""),
                    "bonus_account_year_month": str(row.get("bonus_account_year_month") or ""),
                    "service_name": str(row.get("service_name") or ""),
                    "amount": row.get("amount", 0.0),
                    "payout": row.get("payout", 0.0),
                    "payload": row["payload"],
                    "ingested_at": row["ingested_at"],
                }
                for row in parsed
            ]
        if table == "raw_ym_ads":
            return [
                {
                    "run_id": run_id,
                    "account_id": account_id,
                    "day": row["day"],
                    "campaign_id": str(row.get("_campaignId") or _campaign_id()),
                    "offer_id": row.get("offer_id", ""),
                    "product_id": row.get("product_id", 0),
                    "impressions": row.get("shows", 0),
                    "clicks": row.get("clicks", 0),
                    "cost": row.get("cost_cash_rub", row.get("amount", 0.0)),
                    "orders": row.get("orders", 0),
                    "revenue": row.get("revenue", 0.0),
                    "cost_cash_rub": row.get("cost_cash_rub", row.get("amount", 0.0)),
                    "cost_bonuses": row.get("cost_bonuses", 0.0),
                    "bonus_accrued": row.get("bonus_accrued", 0.0),
                    "bonus_compensated": row.get("bonus_compensated", 0.0),
                    "promo_type": row.get("promo_type", "boost"),
                    "order_id": row.get("order_id"),
                    "ingested_at": row["ingested_at"],
                }
                for row in parsed
            ]
        return [
            {
                "run_id": run_id,
                "account_id": account_id,
                "day": row["day"],
                "offer_id": row.get("offer_id", ""),
                "product_id": row.get("product_id", 0),
                "shows": row.get("shows", 0),
                "clicks": row.get("clicks", 0),
                "to_cart": row.get("to_cart", 0),
                "orders": row.get("orders", 0),
                "revenue": row.get("revenue", 0.0),
                "ingested_at": row["ingested_at"],
            }
            for row in parsed
        ]

    recent = name.endswith("recent")
    out = _collect(
        name,
        f"ym_{name.split('_')[1]}",
        table,
        columns,
        fetch,
        parse,
        watermark=recent,
        backfill_days=None if recent else safe,
    )
    if table == "raw_ym_finance" and isinstance(out, dict):
        out["bonus_rows"] = parse_stats["bonus_rows"]
        if parse_stats["min_event_date"] is not None:
            out["min_event_date"] = parse_stats["min_event_date"].isoformat()
    return out


@shared_task(name="tasks.ym_collect.ym_funnel_recent")
@credentials.marketplace_task("ym")
def ym_funnel_recent() -> dict[str, Any]:
    return _collect_report(
        "ym_funnel_recent", "shows-sales", 3, "raw_ym_funnel", FUNNEL_COLUMNS, parse_shows_sales
    )


@shared_task(name="tasks.ym_collect.ym_funnel_backfill_days")
@credentials.marketplace_task("ym")
def ym_funnel_backfill_days(
    days: int = 14, date_from: str | None = None, date_to: str | None = None
) -> dict[str, Any]:
    res = _collect_report(
        "ym_funnel_backfill_days",
        "shows-sales",
        days,
        "raw_ym_funnel",
        FUNNEL_COLUMNS,
        parse_shows_sales,
        date_from=date_from,
        date_to=date_to,
    )
    if res.get("status") in {"success", "partial"}:
        trigger_post_backfill_rebuild(
            days,
            get_redis_client(),
            start_day=_resolve_backfill_start_day(days, date_from, date_to),
        )
    return res


@shared_task(name="tasks.ym_collect.ym_ads_recent")
@credentials.marketplace_task("ym")
def ym_ads_recent() -> dict[str, Any]:
    return _collect_report(
        "ym_ads_recent", "shows-boost", 3, "raw_ym_ads", ADS_COLUMNS, parse_shows_boost
    )


@shared_task(name="tasks.ym_collect.ym_ads_backfill_days")
@credentials.marketplace_task("ym")
def ym_ads_backfill_days(
    days: int = 30, date_from: str | None = None, date_to: str | None = None
) -> dict[str, Any]:
    res = _collect_report(
        "ym_ads_backfill_days",
        "shows-boost",
        days,
        "raw_ym_ads",
        ADS_COLUMNS,
        parse_shows_boost,
        date_from=date_from,
        date_to=date_to,
    )
    if res.get("status") in {"success", "partial"}:
        trigger_post_backfill_rebuild(
            days,
            get_redis_client(),
            start_day=_resolve_backfill_start_day(days, date_from, date_to),
        )
    return res


@shared_task(name="tasks.ym_collect.ym_backfill_pipeline")
@credentials.marketplace_task("ym")
def ym_backfill_pipeline(dataset: str, days: int = 14) -> dict[str, Any]:
    """Collect, transform and publish one YM backfill sequentially for the same window."""
    safe_days = max(1, min(days, 730))
    collectors = {
        "sales": lambda: ym_orders_backfill_days(safe_days),
        "orders": lambda: ym_orders_backfill_days(safe_days),
        "funnel": lambda: ym_funnel_backfill_days(safe_days),
        "finance": lambda: ym_finance_backfill_days(safe_days),
        "ads": lambda: ym_ads_backfill_days(safe_days),
    }
    if dataset not in collectors:
        raise ValueError(f"unsupported Yandex Market backfill dataset: {dataset}")
    collection = collectors[dataset]()
    if collection.get("status") != "success":
        return {"status": "failed", "stage": "collect", "collection": collection}
    from app.tasks.marts import _run_marts
    from app.tasks.transforms import _run_transform

    transformed = _run_transform(safe_days, "tasks.transforms.transform_backfill_days")
    if transformed.get("status") != "success":
        return {
            "status": "failed",
            "stage": "transform",
            "collection": collection,
            "transform": transformed,
        }
    marts = _run_marts(safe_days, "tasks.marts.build_marts_backfill_days")
    return {
        "status": marts.get("status", "failed"),
        "collection": collection,
        "transform": transformed,
        "marts": marts,
        "days": safe_days,
    }


@shared_task(name="tasks.ym_collect.ym_netting_bonuses_month")
@credentials.marketplace_task("ym")
def ym_netting_bonuses_month(year: int | None = None, month: int | None = None) -> dict[str, Any]:
    """Monthly fallback request for united-netting `netting_bonuses` sheet (monthOfYear)."""
    now = datetime.now(UTC)
    target_year = year or now.year
    target_month = month or now.month

    def fetch(client: YmClient, _wm: datetime | None) -> list[dict[str, Any]]:
        target_cid = _campaign_id()
        body: dict[str, Any] = {
            "businessId": int(_business_id()),
            "campaignIds": [int(target_cid)],
            "monthOfYear": {"year": target_year, "month": target_month},
        }
        rows = [
            normalize_report_row(r)
            for r in client.generate_and_fetch_report(
                "united-netting", body, sheet_name="netting_bonuses"
            )
        ]
        return [r for r in rows if _row_matches_campaign(r, target_cid)]

    return _collect(
        "ym_netting_bonuses_month",
        "ym_netting_bonuses",
        "raw_ym_netting_bonuses",
        NETTING_BONUSES_COLUMNS,
        fetch,
        lambda recs, run_id, account_id: parse_united_netting_bonuses(
            recs, run_id=run_id, account_id=account_id
        ),
    )


@shared_task(name="tasks.ym_collect.ym_marketplace_services_collect")
@credentials.marketplace_task("ym")
def ym_marketplace_services_collect(
    days: int = 30, date_from: str | None = None, date_to: str | None = None
) -> dict[str, Any]:
    """Collect multi-sheet united-marketplace-services XLSX into raw_ym_marketplace_services."""
    safe_days = max(1, min(days, 365))
    now = datetime.now(UTC)
    end_d = _parse_optional_date(date_to) or now.date()
    start_d = _parse_optional_date(date_from) or (end_d - timedelta(days=safe_days))

    def fetch(client: YmClient, _wm: datetime | None) -> list[dict[str, Any]]:
        body: dict[str, Any] = {
            "businessId": int(_business_id()),
            "dateFrom": start_d.isoformat(),
            "dateTo": end_d.isoformat(),
        }
        if not hasattr(client, "generate_and_fetch_multisheet_report"):
            return []
        sheets = client.generate_and_fetch_multisheet_report("united-marketplace-services", body)
        return [{"_sheets": sheets}] if sheets else []

    def parse(
        records: list[dict[str, Any]], *, run_id: str, account_id: str
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rec in records:
            sheets = rec.get("_sheets")
            if isinstance(sheets, dict):
                out.extend(parse_united_marketplace_services(sheets, run_id, account_id))
        return out

    return _collect(
        "ym_marketplace_services_collect",
        "ym_marketplace_services",
        "raw_ym_marketplace_services",
        MARKETPLACE_SERVICES_COLUMNS,
        fetch,
        parse,
    )


@shared_task(name="tasks.ym_collect.ym_finance_recent")
@credentials.marketplace_task("ym")
def ym_finance_recent() -> dict[str, Any]:
    res = _collect_report(
        "ym_finance_recent",
        "united-netting",
        3,
        "raw_ym_finance",
        FINANCE_COLUMNS,
        parse_united_netting,
    )
    if res.get("status") in {"success", "partial"}:
        try:
            res["services_sync"] = ym_marketplace_services_collect(days=7)
        except Exception:
            LOGGER.warning("ym_marketplace_services_recent_sync_failed", exc_info=True)
        min_ev = _parse_optional_date(res.get("min_event_date"))
        if min_ev is not None and (datetime.now(UTC).date() - min_ev).days > 3:
            trigger_post_backfill_rebuild(3, get_redis_client(), start_day=min_ev)
    return res


@shared_task(name="tasks.ym_collect.ym_finance_backfill_days")
@credentials.marketplace_task("ym")
def ym_finance_backfill_days(
    days: int = 30, date_from: str | None = None, date_to: str | None = None
) -> dict[str, Any]:
    res = _collect_report(
        "ym_finance_backfill_days",
        "united-netting",
        days,
        "raw_ym_finance",
        FINANCE_COLUMNS,
        parse_united_netting,
        date_from=date_from,
        date_to=date_to,
    )
    if res.get("status") in {"success", "partial"}:
        try:
            res["services_sync"] = ym_marketplace_services_collect(
                days=days, date_from=date_from, date_to=date_to
            )
        except Exception:
            LOGGER.warning("ym_marketplace_services_backfill_sync_failed", exc_info=True)
        start_day = _resolve_backfill_start_day(days, date_from, date_to)
        min_ev = _parse_optional_date(res.get("min_event_date"))
        if min_ev is not None and min_ev < start_day:
            start_day = min_ev
        trigger_post_backfill_rebuild(days, get_redis_client(), start_day=start_day)
    return res


@shared_task(name="tasks.ym_collect.ym_balance_snapshot")
@credentials.marketplace_task("ym")
def ym_balance_snapshot() -> dict[str, Any]:
    return {
        "status": "unsupported",
        "reason": "Yandex Market Partner API does not expose a balance endpoint",
    }


@shared_task(name="tasks.ym_collect.ym_campaigns_snapshot")
@credentials.marketplace_task("ym")
def ym_campaigns_snapshot() -> dict[str, Any]:
    def parse(
        records: list[dict[str, Any]], *, run_id: str, account_id: str
    ) -> list[dict[str, Any]]:
        import json

        return [
            {
                "run_id": run_id,
                "account_id": account_id,
                "business_id": _business_id(),
                "campaign_id": str(r["id"]),
                "campaign_name": str(r.get("domain") or ""),
                "business_name": str((r.get("business") or {}).get("name") or ""),
                "campaign_type": str(r.get("placementType") or ""),
                "snapshot_ts": datetime.now(UTC),
                "payload": json.dumps(r),
            }
            for r in records
            if str(r.get("id")) == _campaign_id()
        ]

    return _collect(
        "ym_campaigns_snapshot",
        "ym_campaigns",
        "raw_ym_campaigns",
        [
            "run_id",
            "account_id",
            "business_id",
            "campaign_id",
            "campaign_name",
            "business_name",
            "campaign_type",
            "snapshot_ts",
            "payload",
        ],
        lambda c, _: c.campaigns(),
        parse,
    )


@shared_task(name="tasks.ym_collect.ym_bids_snapshot")
@credentials.marketplace_task("ym")
def ym_bids_snapshot() -> dict[str, Any]:
    def parse(
        records: list[dict[str, Any]], *, run_id: str, account_id: str
    ) -> list[dict[str, Any]]:
        return [
            {
                "campaign_id": str(r["sku"]),
                "marketplace": "ym",
                "account_id": account_id,
                "title": str(r["sku"]),
                "status": "active",
                "current_cpm": float(r["bid"]) / 100,
                "updated_at": datetime.now(UTC),
            }
            for r in records
        ]

    return _collect(
        "ym_bids_snapshot",
        "ym_bids",
        "dim_ad_campaign",
        [
            "campaign_id",
            "marketplace",
            "account_id",
            "title",
            "status",
            "current_cpm",
            "updated_at",
        ],
        lambda c, _: c._paged(f"/v2/businesses/{_business_id()}/bids/info", {}, 200),
        parse,
    )
