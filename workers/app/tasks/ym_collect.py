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
    parse_shows_boost_campaigns,
    parse_shows_boost_offers,
    parse_shows_sales,
    parse_stocks,
    parse_tariff_quotes,
    parse_united_marketplace_services,
    parse_united_netting,
    parse_united_netting_bonuses,
    parse_united_netting_with_stats,
)
from common.dates_msk import moscow_today
from common.marketplace_credentials import ensure_ym_account_registered

LOGGER = structlog.get_logger(__name__)

YM_BUSINESS_ID = os.getenv("YM_BUSINESS_ID", "")
YM_CAMPAIGN_ID = os.getenv("YM_CAMPAIGN_ID", "")
YM_ACCOUNT_ID = os.getenv("YM_ACCOUNT_ID") or "default"


def _business_id() -> str:
    return credentials.value("YM_BUSINESS_ID", YM_BUSINESS_ID)


def _campaign_ids() -> tuple[str, ...]:
    cids = credentials.campaign_ids("ym")
    if cids:
        return cids
    if YM_CAMPAIGN_ID:
        from common.env_validation import parse_ym_campaign_ids

        try:
            return parse_ym_campaign_ids(YM_CAMPAIGN_ID)
        except ValueError:
            return ()
    return ()


def _campaign_id() -> str:
    cids = _campaign_ids()
    return cids[0] if cids else ""


def _primary_account_id() -> str:
    targets = _targets()
    if targets:
        return targets[0][1]
    return credentials.primary_account_id("ym", YM_ACCOUNT_ID)


def _account_id() -> str:
    return _primary_account_id()


def _targets(account_id: str | None = None) -> list[tuple[str, str]]:
    targets = credentials.ym_targets(account_id=account_id)
    if targets:
        return targets
    if YM_CAMPAIGN_ID:
        from common.marketplace_credentials import build_ym_campaign_accounts, parse_ym_campaign_ids

        try:
            cids = parse_ym_campaign_ids(YM_CAMPAIGN_ID)
        except ValueError:
            return []
        mapping = build_ym_campaign_accounts(cids, YM_ACCOUNT_ID)
        out = [(cid, mapping[cid]) for cid in cids]
        if account_id is not None and account_id != "":
            out = [(cid, aid) for cid, aid in out if aid == account_id]
        return out
    return []


def _missing_ym_keys() -> list[str]:
    missing = [k for k in ("YM_API_KEY", "YM_BUSINESS_ID") if not credentials.value(k)]
    if not _campaign_ids():
        missing.append("YM_CAMPAIGN_ID")
    return missing


def _client() -> YmClient | None:
    key = credentials.value("YM_API_KEY")
    return YmClient(key) if key and _business_id() and _campaign_ids() else None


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
    if ch_client is not None and hasattr(ch_client, "query"):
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
    extra_account_ids: list[str] | None = None,
    extra_meta: dict[str, Any] | None = None,
    skip_watermark_if: Any = None,
) -> dict[str, Any]:
    status = "partial" if completed_to is not None else "rate_limited"
    wm_accounts = list(dict.fromkeys(extra_account_ids or [account_id]))
    if watermark and completed_to is not None:
        wm_ts = datetime.combine(completed_to, datetime.max.time(), tzinfo=UTC)
        for wm_aid in wm_accounts:
            set_watermark(ch, source, wm_aid, wm_ts)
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
    meta: dict[str, Any] = {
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
    if extra_account_ids:
        meta["account_ids"] = list(extra_account_ids)
    if extra_meta:
        for k, v in extra_meta.items():
            if k == "accounts" and isinstance(v, dict):
                meta["accounts"] = {
                    acc_id: (
                        {**acc_info, "status": status}
                        if isinstance(acc_info, dict)
                        else {"status": status}
                    )
                    for acc_id, acc_info in v.items()
                }
            else:
                meta[k] = v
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
    campaign_id: str | None = None,
    watermark: bool = False,
    backfill_days: int | None = None,
    retry_kwargs: dict[str, Any] | None = None,
    bind_retry_account: bool = True,
    extra_account_ids: list[str] | None = None,
    extra_meta: dict[str, Any] | None = None,
    skip_watermark_if: Any = None,
    success_meta_fn: Any = None,
) -> dict[str, Any]:
    resolved_account = account_id or _account_id()
    task_name = f"tasks.ym_collect.{name}"
    run_id, started = new_run_context()
    client = _client()
    if client is None:
        missing = _missing_ym_keys()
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
        ensure_ym_account_registered(
            ch, resolved_account, organization_id=credentials.organization_id("ym")
        )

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
            guard = skip_watermark_if(ch, state) if skip_watermark_if is not None else None
            if watermark and guard is None:
                set_watermark(ch, source, resolved_account, now)
        with contextlib.suppress(Exception):
            redis_client.delete(f"ym:backfill:progress:{source}:{resolved_account}")
        inserted = int(state["total_inserted"])
        if guard is not None:
            guard_status = str(guard.get("status") or "partial")
            guard_reason = str(guard.get("reason") or "")
            guard_meta: dict[str, Any] = {
                "account_id": resolved_account,
                "published": False,
                "rows": inserted,
            }
            if campaign_id:
                guard_meta["campaign_id"] = campaign_id
            if extra_account_ids:
                guard_meta["account_ids"] = list(extra_account_ids)
            if extra_meta:
                guard_meta.update(extra_meta)
            if guard.get("meta"):
                guard_meta.update(guard["meta"])
            if guard_reason:
                guard_meta["reason"] = guard_reason
            log_task_run(
                ch,
                task_name,
                run_id,
                started,
                guard_status,
                inserted,
                guard_reason or f"{source} partial",
                meta=guard_meta,
            )
            return {
                "status": guard_status,
                "reason": guard_reason,
                "rows": inserted,
                "run_id": run_id,
                "account_id": resolved_account,
                **dict(guard.get("result") or {}),
            }
        success_meta: dict[str, Any] = {
            "account_id": resolved_account,
            "published": False,
            "rows": inserted,
        }
        if campaign_id:
            success_meta["campaign_id"] = campaign_id
        if extra_account_ids:
            success_meta["account_ids"] = list(extra_account_ids)
        if extra_meta:
            success_meta.update(extra_meta)
        if callable(success_meta_fn):
            dynamic_meta = success_meta_fn(state)
            if dynamic_meta:
                success_meta.update(dynamic_meta)
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "success",
            inserted,
            f"{source} collected",
            meta=success_meta,
        )
        return {
            "status": "success",
            "rows": inserted,
            "run_id": run_id,
            "account_id": resolved_account,
        }
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired", "account_id": resolved_account}
    except YmRateLimitError as exc:
        eff_retry_kwargs = dict(retry_kwargs or {})
        if bind_retry_account:
            eff_retry_kwargs.setdefault("account_id", resolved_account)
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
            retry_kwargs=eff_retry_kwargs,
            backfill_days=backfill_days,
            extra_account_ids=extra_account_ids,
            extra_meta=extra_meta,
        )
    except Exception as exc:
        fail_meta: dict[str, Any] = {"account_id": resolved_account, "source": source}
        if campaign_id:
            fail_meta["campaign_id"] = campaign_id
        if extra_account_ids:
            fail_meta["account_ids"] = list(extra_account_ids)
        if extra_meta:
            for k, v in extra_meta.items():
                if k == "accounts" and isinstance(v, dict):
                    fail_meta["accounts"] = {
                        acc_id: (
                            {**acc_info, "status": "failed"}
                            if isinstance(acc_info, dict)
                            else {"status": "failed"}
                        )
                        for acc_id, acc_info in v.items()
                    }
                else:
                    fail_meta[k] = v
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "failed",
            int(state["total_inserted"]),
            str(exc),
            meta=fail_meta,
        )
        raise
    finally:
        client.close()


def _aggregate_target_results(
    results: list[tuple[str, str, dict[str, Any]]],
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if len(results) == 1:
        res = dict(results[0][2])
        if extra:
            res.update(extra)
        return res
    accounts_meta: dict[str, dict[str, Any]] = {}
    statuses: list[str] = []
    total_rows = 0
    for cid, aid, res in results:
        st = str(res.get("status") or "failed")
        rows = int(res.get("rows") or 0)
        total_rows += rows
        statuses.append(st)
        entry: dict[str, Any] = {"campaign_id": cid, "status": st, "rows": rows}
        if res.get("reason"):
            entry["reason"] = res["reason"]
        if res.get("error"):
            entry["error"] = res["error"]
        accounts_meta[aid] = entry
    if all(s == "success" for s in statuses):
        overall = "success"
    elif all(s == "skipped" for s in statuses):
        overall = "skipped"
    elif any(s in {"success", "partial"} for s in statuses):
        overall = "partial"
    elif any(s == "rate_limited" for s in statuses):
        overall = "rate_limited"
    else:
        overall = "failed"
    out: dict[str, Any] = {"status": overall, "rows": total_rows, "accounts": accounts_meta}
    if extra:
        out.update(extra)
    return out


def _run_for_targets(
    account_id: str | None,
    fn: Any,
) -> dict[str, Any]:
    targets = _targets(account_id)
    if not targets:
        missing = _missing_ym_keys()
        return {
            "status": "skipped",
            "reason": (
                f"Яндекс Маркет (ym): не заданы обязательные параметры ({', '.join(missing)})"
            ),
        }
    if len(targets) == 1:
        cid, aid = targets[0]
        return dict(fn(cid, aid))
    results: list[tuple[str, str, dict[str, Any]]] = []
    last_exc: Exception | None = None
    for cid, aid in targets:
        try:
            res = fn(cid, aid)
        except Exception as exc:
            last_exc = exc
            LOGGER.warning(
                "ym_campaign_target_failed",
                campaign_id=cid,
                account_id=aid,
                error=str(exc),
                exc_info=True,
            )
            res = {"status": "failed", "rows": 0, "error": str(exc)}
        results.append((cid, aid, res))
    aggregated = _aggregate_target_results(results)
    if aggregated["status"] == "failed" and last_exc is not None:
        raise last_exc
    return aggregated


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
    "business_id",
    "shop_id",
    "attribution_level",
    "attribution_type",
    "day",
    "campaign_id",
    "offer_id",
    "product_id",
    "impressions",
    "clicks",
    "cart_additions",
    "cost",
    "calculated_cost",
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
ADS_OFFERS_COLUMNS = [
    "run_id",
    "account_id",
    "business_id",
    "shop_id",
    "attribution_level",
    "attribution_type",
    "date_from",
    "date_to",
    "offer_id",
    "sales_campaign_ids",
    "shows",
    "clicks",
    "cart_additions",
    "ordered_count",
    "ordered_amount",
    "calculated_cost",
    "payload",
    "ingested_at",
]
FINANCE_COLUMNS = [
    "run_id",
    "account_id",
    "transaction_id",
    "event_date",
    "order_id",
    "offer_id",
    "business_id",
    "partner_id",
    "contract_number",
    "fulfillment_model",
    "bank_order_id",
    "bank_order_date",
    "bank_order_amount",
    "currency",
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
    "business_id",
    "shop_id",
    "ad_campaign_id",
    "attribution_level",
    "fulfillment_model",
    "service_row_id",
    "service_sheet",
    "service_category",
    "service_name",
    "event_date",
    "order_id",
    "offer_id",
    "campaign_id",
    "shows",
    "budget",
    "prepayment",
    "postpayment",
    "payment_amount",
    "act_date",
    "source_row_num",
    "currency",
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
    end = moscow_today()
    start = (
        from_value.astimezone(UTC).date()
        if isinstance(from_value, datetime)
        else end - timedelta(days=1)
    )
    return start, end


def _orders_for_target(
    days: int,
    *,
    campaign_id: str,
    account_id: str,
    recent: bool = False,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
) -> dict[str, Any]:
    safe = max(1, min(days, 365))
    run_id, started = new_run_context()
    client = _client()
    if client is None:
        missing = _missing_ym_keys()
        return {
            "status": "skipped",
            "reason": (
                f"Яндекс Маркет (ym): не заданы обязательные параметры ({', '.join(missing)})"
            ),
        }
    ch = get_ch_client()
    redis_client = get_redis_client()
    resolved_account = account_id
    source = "ym_orders"
    sync_cfg = _get_ym_sync_settings(ch, source)
    if recent and not sync_cfg["enabled"]:
        client.close()
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    with contextlib.suppress(Exception):
        ensure_ym_account_registered(
            ch, resolved_account, organization_id=credentials.organization_id("ym")
        )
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
                    campaign_id=campaign_id,
                )
                lock.ensure_held()
                records = [
                    r for r in records if str(r.get("campaignId", campaign_id)) == campaign_id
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
                "campaign_id": campaign_id,
                "from": start.isoformat(),
                "to": now.date().isoformat(),
                "published": False,
                "rows": total_inserted,
            },
        )
        return {
            "status": "success",
            "rows": total_inserted,
            "days": safe,
            "run_id": run_id,
            "account_id": resolved_account,
        }
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired", "account_id": resolved_account}
    except YmRateLimitError as exc:
        retry_kw: dict[str, Any] = {"account_id": resolved_account}
        if not recent:
            retry_kw["days"] = safe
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
            retry_kwargs=retry_kw,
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
            meta={"account_id": resolved_account, "campaign_id": campaign_id, "source": source},
        )
        raise
    finally:
        client.close()


def _orders(
    days: int,
    *,
    recent: bool = False,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    targets = _targets(account_id)
    if len(targets) <= 1 and account_id is None:
        cid = targets[0][0] if targets else _campaign_id()
        aid = targets[0][1] if targets else _account_id()
        return _orders_for_target(
            days,
            campaign_id=cid,
            account_id=aid,
            recent=recent,
            date_from=date_from,
            date_to=date_to,
        )
    return _run_for_targets(
        account_id,
        lambda cid, aid: _orders_for_target(
            days,
            campaign_id=cid,
            account_id=aid,
            recent=recent,
            date_from=date_from,
            date_to=date_to,
        ),
    )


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
def ym_orders_recent(account_id: str | None = None) -> dict[str, Any]:
    return _orders(30, recent=True, account_id=account_id)


@shared_task(name="tasks.ym_collect.ym_orders_backfill_days")
@credentials.marketplace_task("ym")
def ym_orders_backfill_days(
    days: int = 14,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    orders = _orders(days, date_from=date_from, date_to=date_to, account_id=account_id)
    if orders.get("status") not in {"success", "partial"}:
        return orders
    stats = _order_stats(
        days, recent=False, date_from=date_from, date_to=date_to, account_id=account_id
    )
    trigger_post_backfill_rebuild(
        days,
        get_redis_client(),
        start_day=_resolve_backfill_start_day(days, date_from, date_to),
    )
    return {**orders, "stats_rows": stats.get("rows", 0), "stats_status": stats.get("status")}


def _order_stats_for_target(
    days: int,
    *,
    campaign_id: str,
    account_id: str,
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
                account_id,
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
            win_records = client.stats_orders(campaign_id, start, end)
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
        account_id=account_id,
        campaign_id=campaign_id,
        watermark=recent,
        backfill_days=None if recent else max(1, min(days, 365)),
        retry_kwargs=(
            {"account_id": account_id} if recent else {"days": days, "account_id": account_id}
        ),
    )


def _order_stats(
    days: int,
    *,
    recent: bool,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    targets = _targets(account_id)
    if len(targets) <= 1 and account_id is None:
        cid = targets[0][0] if targets else _campaign_id()
        aid = targets[0][1] if targets else _account_id()
        return _order_stats_for_target(
            days,
            campaign_id=cid,
            account_id=aid,
            recent=recent,
            date_from=date_from,
            date_to=date_to,
        )
    return _run_for_targets(
        account_id,
        lambda cid, aid: _order_stats_for_target(
            days,
            campaign_id=cid,
            account_id=aid,
            recent=recent,
            date_from=date_from,
            date_to=date_to,
        ),
    )


@shared_task(name="tasks.ym_collect.ym_order_stats_recent")
@credentials.marketplace_task("ym")
def ym_order_stats_recent(account_id: str | None = None) -> dict[str, Any]:
    return _order_stats(60, recent=True, account_id=account_id)


@shared_task(name="tasks.ym_collect.ym_order_stats_backfill_days")
@credentials.marketplace_task("ym")
def ym_order_stats_backfill_days(
    days: int = 14,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    res = _order_stats(
        days, recent=False, date_from=date_from, date_to=date_to, account_id=account_id
    )
    if res.get("status") in {"success", "partial"}:
        trigger_post_backfill_rebuild(
            days,
            get_redis_client(),
            start_day=_resolve_backfill_start_day(days, date_from, date_to),
        )
    return res


@shared_task(name="tasks.ym_collect.ym_tariff_quotes_snapshot")
@credentials.marketplace_task("ym")
def ym_tariff_quotes_snapshot(account_id: str | None = None) -> dict[str, Any]:
    shared_mappings: list[dict[str, Any]] | None = None

    def make_fetch(cid: str) -> Any:
        def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
            nonlocal shared_mappings
            if shared_mappings is None:
                shared_mappings = client.offer_mappings(_business_id())
            mappings = shared_mappings
            prices = {str(row.get("offerId") or ""): row for row in client.offer_prices(cid)}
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
                quotes = client.calculate_tariffs(cid, [entry for _, entry in batch])
                result.extend(
                    {**quote, "_offerId": offer_id, "_price": entry["price"]}
                    for (offer_id, entry), quote in zip(batch, quotes, strict=True)
                )
            return result

        return fetch

    cols = [
        "run_id",
        "account_id",
        "offer_id",
        "price",
        "fee",
        "acquiring",
        "logistics",
        "payload",
        "snapshot_ts",
    ]
    targets = _targets(account_id)
    if len(targets) <= 1 and account_id is None:
        cid = targets[0][0] if targets else ""
        return _collect(
            "ym_tariff_quotes_snapshot",
            "ym_tariffs",
            "raw_ym_tariff_quotes",
            cols,
            make_fetch(cid),
            parse_tariff_quotes,
        )

    return _run_for_targets(
        account_id,
        lambda cid, aid: _collect(
            "ym_tariff_quotes_snapshot",
            "ym_tariffs",
            "raw_ym_tariff_quotes",
            cols,
            make_fetch(cid),
            parse_tariff_quotes,
            account_id=aid,
            campaign_id=cid,
        ),
    )


def _campaign_placement_types(
    ch: Any, client: YmClient, targets: list[tuple[str, str]]
) -> dict[str, str]:
    types: dict[str, str] = {}
    aids = [aid for _, aid in targets]
    if ch is not None and aids and hasattr(ch, "query"):
        with contextlib.suppress(Exception):
            for cid, ctype in ch.query(
                "SELECT campaign_id, campaign_type FROM raw_ym_campaigns FINAL"
                " WHERE account_id IN {aids:Array(String)}",
                parameters={"aids": aids},
            ).result_rows:
                if cid and ctype:
                    types[str(cid)] = str(ctype).upper()
    missing = [cid for cid, _ in targets if cid not in types]
    if missing:
        with contextlib.suppress(Exception):
            for row in client.campaigns():
                cid = str(row.get("id") or "")
                ctype = str(row.get("placementType") or "").upper()
                if cid and ctype:
                    types[cid] = ctype
    return types


@shared_task(name="tasks.ym_collect.ym_stocks_snapshot")
@credentials.marketplace_task("ym")
def ym_stocks_snapshot(account_id: str | None = None) -> dict[str, Any]:
    targets = _targets(account_id)
    stock_mode = os.getenv("YM_STOCK_MODE", "grouped")
    placement_cache: dict[str, str] | None = None

    def run_target(cid: str, aid: str) -> dict[str, Any]:
        def fetch(client: YmClient, _: datetime) -> list[dict[str, Any]]:
            nonlocal placement_cache
            if stock_mode == "partner":
                if placement_cache is None:
                    placement_cache = _campaign_placement_types(get_ch_client(), client, targets)
                if placement_cache.get(cid, "") != "FBY":
                    return client.partner_stocks(_business_id(), cid)
            return [{**row, "_campaignId": cid} for row in client.stocks(cid)]

        return _collect(
            "ym_stocks_snapshot",
            "ym_stocks",
            "raw_ym_stocks",
            STOCK_COLUMNS,
            fetch,
            lambda r, **kw: parse_stocks(r, snapshot_ts=datetime.now(UTC), **kw),
            account_id=aid,
            campaign_id=cid,
        )

    return _run_for_targets(account_id, run_target)


@shared_task(name="tasks.ym_collect.ym_prices_snapshot")
@credentials.marketplace_task("ym")
def ym_prices_snapshot(account_id: str | None = None) -> dict[str, Any]:
    return _run_for_targets(
        account_id,
        lambda cid, aid: _collect(
            "ym_prices_snapshot",
            "ym_prices",
            "raw_ym_prices",
            PRICE_COLUMNS,
            lambda c, _: c.offer_prices(cid),
            lambda r, **kw: parse_prices(r, snapshot_ts=datetime.now(UTC), **kw),
            account_id=aid,
            campaign_id=cid,
        ),
    )


@shared_task(name="tasks.ym_collect.ym_offer_mappings_snapshot")
@credentials.marketplace_task("ym")
def ym_offer_mappings_snapshot(account_id: str | None = None) -> dict[str, Any]:
    shared_mappings: list[dict[str, Any]] | None = None

    def make_fetch() -> Any:
        def fetch(client: YmClient, _: datetime) -> list[dict[str, Any]]:
            nonlocal shared_mappings
            if shared_mappings is None:
                shared_mappings = client.offer_mappings(_business_id())
            return shared_mappings

        return fetch

    targets = _targets(account_id)
    if len(targets) <= 1 and account_id is None:
        return _collect(
            "ym_offer_mappings_snapshot",
            "ym_catalog",
            "raw_ym_offer_mappings",
            OFFER_MAPPING_COLUMNS,
            make_fetch(),
            parse_offer_mappings,
        )

    return _run_for_targets(
        account_id,
        lambda cid, aid: _collect(
            "ym_offer_mappings_snapshot",
            "ym_catalog",
            "raw_ym_offer_mappings",
            OFFER_MAPPING_COLUMNS,
            make_fetch(),
            parse_offer_mappings,
            account_id=aid,
            campaign_id=cid,
        ),
    )


def _campaign_rows(client: YmClient, fetch: Any) -> list[dict[str, Any]]:
    cids = _campaign_ids()
    if cids:
        campaigns = list(cids)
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


_CAMPAIGN_ROW_KEYS = (
    "partnerId",
    "campaignId",
    "saleCampaignId",
    "SALE_CAMPAIGN_ID",
    "ID магазинов",
    "ID магазина",
    "Номер кампании",
)
_ORDER_ROW_KEYS = ("orderId", "order_id", "Номер заказа", "Номер заказа или отгрузки")


def _extract_row_campaign_ids(row: dict[str, Any]) -> list[str]:
    for key in _CAMPAIGN_ROW_KEYS:
        raw = row.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        parts = [
            cid for p in str(raw).replace(";", ",").split(",") if (cid := _normalize_campaign_id(p))
        ]
        if parts:
            return parts
    return []


def _extract_row_order_id(row: dict[str, Any]) -> int | None:
    for key in _ORDER_ROW_KEYS:
        raw = row.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        norm = _normalize_campaign_id(raw)
        if norm.isdigit() and int(norm) > 0:
            return int(norm)
    return None


def _load_order_owners(
    ch: Any, rows: list[dict[str, Any]], account_ids: list[str]
) -> dict[int, str]:
    if ch is None or not account_ids or not hasattr(ch, "query"):
        return {}
    order_ids = sorted({oid for row in rows if (oid := _extract_row_order_id(row)) is not None})
    if not order_ids:
        return {}
    owners: dict[int, str] = {}
    with contextlib.suppress(Exception):
        for offset in range(0, len(order_ids), 2000):
            batch = order_ids[offset : offset + 2000]
            for oid, aid in ch.query(
                "SELECT DISTINCT order_id, account_id FROM raw_ym_orders"
                " WHERE account_id IN {aids:Array(String)} AND order_id IN {oids:Array(UInt64)}",
                parameters={"aids": account_ids, "oids": batch},
            ).result_rows:
                if oid is not None and aid:
                    owners[int(oid)] = str(aid)
    return owners


def _route_ym_business_rows(
    rows: list[dict[str, Any]],
    targets: list[tuple[str, str]],
    *,
    primary_account_id: str,
    ch: Any = None,
    order_owners_cache: dict[int, str] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], int]:
    """Route business-wide YM report rows to account_ids without duplicating shared rows.

    Returns (rows_by_account_id, dropped_foreign_count).
    """
    cid_to_aid = {_normalize_campaign_id(cid): aid for cid, aid in targets}
    aid_to_cid = {aid: cid for cid, aid in targets}
    all_aids = [aid for _, aid in targets]
    if order_owners_cache is None:
        order_owners_cache = _load_order_owners(ch, rows, all_aids)
    else:
        missing_oids = [
            row
            for row in rows
            if (oid := _extract_row_order_id(row)) is not None and oid not in order_owners_cache
        ]
        if missing_oids:
            order_owners_cache.update(_load_order_owners(ch, missing_oids, all_aids))

    routed: dict[str, list[dict[str, Any]]] = {aid: [] for _, aid in targets}
    dropped_foreign = 0
    primary_cid = aid_to_cid.get(primary_account_id, targets[0][0] if targets else "")

    for row in rows:
        explicit_cids = _extract_row_campaign_ids(row)
        if explicit_cids:
            matched_cid = next((c for c in explicit_cids if c in cid_to_aid), None)
            if matched_cid is None:
                dropped_foreign += 1
                continue
            target_aid = cid_to_aid[matched_cid]
            routed[target_aid].append({**row, "_campaignId": matched_cid})
            continue
        oid = _extract_row_order_id(row)
        if oid is not None and oid in order_owners_cache:
            owner_aid = order_owners_cache[oid]
            if owner_aid in routed:
                routed[owner_aid].append(
                    {**row, "_campaignId": aid_to_cid.get(owner_aid, primary_cid)}
                )
                continue
        if primary_account_id in routed:
            routed[primary_account_id].append({**row, "_campaignId": primary_cid})

    return routed, dropped_foreign


def _row_matches_campaign(
    row: dict[str, Any], target_cid: str, *, allow_unattributed: bool = False
) -> bool:
    parts = _extract_row_campaign_ids(row)
    if parts:
        return _normalize_campaign_id(target_cid) in parts
    return allow_unattributed


def _collect_shows_sales_report(
    name: str,
    days: int,
    table: str,
    columns: list[str],
    parser: Any,
    *,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    safe = max(1, min(days, 730))
    recent = name.endswith("recent")

    campaign_index = 0

    def run_target(cid: str, aid: str) -> dict[str, Any]:
        nonlocal campaign_index
        if campaign_index > 0 and REPORT_WINDOW_PAUSE_SECONDS > 0:
            sleep_seconds(REPORT_WINDOW_PAUSE_SECONDS)
        campaign_index += 1

        def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
            source = "ym_funnel"
            explicit_from = _parse_optional_date(date_from)
            explicit_to = _parse_optional_date(date_to)
            end_limit = min(explicit_to, now.date()) if explicit_to else now.date()
            if explicit_from is not None:
                start = explicit_from
            elif recent:
                ch = get_ch_client()
                sync_cfg = _get_ym_sync_settings(ch, source)
                wm = get_watermark(
                    ch, source, aid, initial_days=max(safe, sync_cfg["history_days"])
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
                body: dict[str, Any] = {
                    "dateFrom": start.isoformat(),
                    "dateTo": end.isoformat(),
                    "campaignId": int(cid),
                    "grouping": "OFFERS",
                }
                report_rows = [
                    normalize_report_row(r)
                    for r in client.generate_and_fetch_report("shows-sales", body)
                ]
                win_records = [
                    {**row, "_campaignId": cid}
                    for row in report_rows
                    if _row_matches_campaign(row, cid, allow_unattributed=True)
                ]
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

        return _collect(
            name,
            "ym_funnel",
            table,
            columns,
            fetch,
            parse,
            account_id=aid,
            campaign_id=cid,
            watermark=recent,
            backfill_days=None if recent else safe,
            retry_kwargs={"account_id": aid} if recent else {"days": safe, "account_id": aid},
        )

    return _run_for_targets(account_id, run_target)


def _format_finance_rows(
    parsed: list[dict[str, Any]], *, run_id: str, account_id: str
) -> list[dict[str, Any]]:
    return [
        {
            "run_id": run_id,
            "account_id": account_id,
            "transaction_id": row.get("transaction_id", ""),
            "event_date": row["day"],
            "order_id": row.get("order_id"),
            "offer_id": row.get("offer_id", ""),
            "business_id": str(row.get("business_id") or ""),
            "partner_id": str(row.get("partner_id") or ""),
            "contract_number": str(row.get("contract_number") or ""),
            "fulfillment_model": str(row.get("fulfillment_model") or ""),
            "bank_order_id": str(row.get("bank_order_id") or ""),
            "bank_order_date": row.get("bank_order_date"),
            "bank_order_amount": row.get("bank_order_amount"),
            "currency": str(row.get("currency") or "RUB"),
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


def _affected_year_months(start_d: date, end_d: date) -> list[tuple[int, int]]:
    if end_d < start_d:
        start_d, end_d = end_d, start_d
    out: list[tuple[int, int]] = []
    yr, mo = start_d.year, start_d.month
    while (yr, mo) <= (end_d.year, end_d.month):
        out.append((yr, mo))
        if mo == 12:
            yr, mo = yr + 1, 1
        else:
            mo += 1
    return out


def _account_has_orders_or_sales(
    ch: Any, account_ids: list[str], start_d: date | None, end_d: date | None
) -> bool:
    if ch is None or not account_ids or start_d is None or end_d is None:
        return False
    if not hasattr(ch, "query"):
        return False
    params = {"aids": account_ids, "d1": start_d, "d2": end_d}
    with contextlib.suppress(Exception):
        rows = ch.query(
            "SELECT count() FROM raw_ym_orders"
            " WHERE account_id IN {aids:Array(String)}"
            " AND toDate(created_at) BETWEEN {d1:Date} AND {d2:Date}",
            parameters=params,
        ).result_rows
        if rows and int(rows[0][0] or 0) > 0:
            return True
    with contextlib.suppress(Exception):
        rows = ch.query(
            "SELECT count() FROM stg_sales"
            " WHERE marketplace = 'ym' AND account_id IN {aids:Array(String)}"
            " AND day BETWEEN {d1:Date} AND {d2:Date}",
            parameters=params,
        ).result_rows
        if rows and int(rows[0][0] or 0) > 0:
            return True
    return False


def _validate_attribution_type(attribution_type: str | None) -> str:
    val = str(attribution_type or "CLICKS").strip().upper()
    if val not in {"CLICKS", "SHOWS"}:
        raise ValueError(f"Unsupported Yandex Market attribution_type: {val!r}")
    return val


def _format_ads_rows(
    parsed: list[dict[str, Any]],
    *,
    run_id: str,
    account_id: str,
    default_cid: str,
    business_id: str = "",
    attribution_type: str = "CLICKS",
) -> list[dict[str, Any]]:
    return [
        {
            "run_id": run_id,
            "account_id": account_id,
            "business_id": str(row.get("business_id") or business_id),
            "shop_id": str(row.get("shop_id") or ""),
            "attribution_level": str(row.get("attribution_level") or "business"),
            "attribution_type": str(row.get("attribution_type") or attribution_type),
            "day": row["day"],
            "campaign_id": str(
                row.get("campaign_id")
                or row.get("_campaignId")
                or ("" if row.get("attribution_level") == "business" else default_cid)
            ),
            "offer_id": row.get("offer_id", ""),
            "product_id": row.get("product_id", 0),
            "impressions": row.get("impressions", row.get("shows", 0)),
            "clicks": row.get("clicks", 0),
            "cart_additions": row.get("cart_additions", 0),
            "cost": row.get("cost", row.get("cost_cash_rub", row.get("amount", 0.0))),
            "calculated_cost": row.get("calculated_cost", 0.0),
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


def _collect_business_report(
    name: str,
    report_type: str,
    days: int,
    table: str,
    columns: list[str],
    parser: Any,
    *,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
    account_id: str | None = None,
    attribution_type: str = "CLICKS",
) -> dict[str, Any]:
    safe = max(1, min(days, 730))
    recent = name.endswith("recent")
    source = f"ym_{name.split('_')[1]}"
    attr_type = _validate_attribution_type(attribution_type)
    biz_id = _business_id()
    all_targets = _targets(None)
    active_targets = _targets(account_id)
    primary_aid = _primary_account_id()
    lock_aid = account_id or primary_aid
    aid_to_cid = {aid: cid for cid, aid in all_targets}
    parse_stats: dict[str, Any] = {
        "bonus_rows": 0,
        "offers_rows": 0,
        "min_event_date": None,
        "requested_from": None,
        "requested_to": None,
        "read_rows": 0,
        "accepted_money": 0,
        "accepted_bonus": 0,
        "cancelled_money": 0,
        "filtered_out": 0,
        "rejected": 0,
        "rejected_reasons": {},
    }
    order_owners_cache: dict[int, str] = {}

    def _delete_ads_slice(ch_client: Any, win_start: date, win_end: date) -> None:
        if not hasattr(ch_client, "command"):
            return
        try:
            ch_client.command(
                "ALTER TABLE raw_ym_ads DELETE WHERE account_id = {aid:String}"
                " AND business_id = {bid:String}"
                " AND attribution_type = {atype:String}"
                " AND day BETWEEN {d1:Date} AND {d2:Date}",
                parameters={
                    "aid": primary_aid,
                    "bid": biz_id,
                    "atype": attr_type,
                    "d1": win_start,
                    "d2": win_end,
                },
            )
        except Exception:
            LOGGER.warning(
                "ym_ads_slice_delete_failed",
                account_id=primary_aid,
                business_id=biz_id,
                attribution_type=attr_type,
                date_from=win_start.isoformat(),
                date_to=win_end.isoformat(),
                exc_info=True,
            )

    def _delete_ads_offers_slice(ch_client: Any, win_start: date, win_end: date) -> None:
        if not hasattr(ch_client, "command"):
            return
        try:
            ch_client.command(
                "ALTER TABLE raw_ym_ads_offers DELETE WHERE account_id = {aid:String}"
                " AND business_id = {bid:String}"
                " AND attribution_type = {atype:String}"
                " AND date_from = {d1:Date} AND date_to = {d2:Date}",
                parameters={
                    "aid": primary_aid,
                    "bid": biz_id,
                    "atype": attr_type,
                    "d1": win_start,
                    "d2": win_end,
                },
            )
        except Exception:
            LOGGER.warning(
                "ym_ads_offers_slice_delete_failed",
                account_id=primary_aid,
                business_id=biz_id,
                attribution_type=attr_type,
                date_from=win_start.isoformat(),
                date_to=win_end.isoformat(),
                exc_info=True,
            )

    def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
        ch = get_ch_client()
        explicit_from = _parse_optional_date(date_from)
        explicit_to = _parse_optional_date(date_to)
        end_limit = min(explicit_to, now.date()) if explicit_to else now.date()
        if explicit_from is not None:
            start = explicit_from
        elif recent:
            sync_cfg = _get_ym_sync_settings(ch, source)
            wms = [
                get_watermark(ch, source, aid, initial_days=max(safe, sync_cfg["history_days"]))
                for _, aid in active_targets
            ]
            start = (min(wms) - timedelta(days=sync_cfg["overlap_days"])).date()
        else:
            start = (now - timedelta(days=safe)).date()
        start = max(date(2022, 1, 1), min(start, end_limit))
        req_start = start
        req_end = end_limit
        parse_stats["requested_from"] = req_start
        parse_stats["requested_to"] = req_end
        flush = _WINDOW_FLUSH_CTX.get()
        result: list[dict[str, Any]] = []
        window_index = 0
        while start <= end_limit:
            if window_index > 0 and flush is not None and REPORT_WINDOW_PAUSE_SECONDS > 0:
                sleep_seconds(REPORT_WINDOW_PAUSE_SECONDS)
            end = min(start + timedelta(days=29), end_limit)
            body: dict[str, Any] = {
                "dateFrom": start.isoformat(),
                "dateTo": end.isoformat(),
                "businessId": int(biz_id),
            }
            if report_type == "shows-boost":
                body["attributionType"] = attr_type
                if hasattr(client, "generate_and_fetch_shows_boost_report"):
                    sb_result = client.generate_and_fetch_shows_boost_report(body)
                    raw_campaigns = list(sb_result.get("campaigns") or [])
                    raw_offers = list(sb_result.get("offers") or [])
                    LOGGER.info(
                        "ym_shows_boost_fetched",
                        report_id=sb_result.get("report_id", ""),
                        status=sb_result.get("status", ""),
                        sheets=sb_result.get("sheets", []),
                        campaigns_raw_count=len(raw_campaigns),
                        offers_raw_count=len(raw_offers),
                        attribution_type=attr_type,
                        date_from=start.isoformat(),
                        date_to=end.isoformat(),
                    )
                else:
                    raw_campaigns = list(client.generate_and_fetch_report(report_type, body))
                    raw_offers = []
                    LOGGER.info(
                        "ym_shows_boost_fetched_fallback",
                        campaigns_raw_count=len(raw_campaigns),
                        offers_raw_count=0,
                        attribution_type=attr_type,
                        date_from=start.isoformat(),
                        date_to=end.isoformat(),
                    )
                # Always store business-level shows-boost data under primary_aid with shop_id=""
                # NEVER match saleCampaignId against shop cid_to_aid!
                parsed_offers = (
                    parse_shows_boost_offers(
                        raw_offers,
                        run_id="00000000-0000-0000-0000-000000000000",
                        account_id=primary_aid,
                        business_id=biz_id,
                        attribution_type=attr_type,
                        date_from=start,
                        date_to=end,
                    )
                    if raw_offers
                    else []
                )
                # Atomic slice replacement AFTER download & parse succeed
                _delete_ads_slice(ch, start, end)
                if parsed_offers:
                    _delete_ads_offers_slice(ch, start, end)
                    try:
                        parse_stats["offers_rows"] += int(
                            insert_rows(ch, "raw_ym_ads_offers", ADS_OFFERS_COLUMNS, parsed_offers)
                            or 0
                        )
                    except Exception:
                        LOGGER.warning(
                            "ym_ads_offers_insert_failed",
                            account_id=primary_aid,
                            rows=len(parsed_offers),
                            exc_info=True,
                        )
                win_records = [
                    {
                        **normalize_report_row(row),
                        "_accountId": primary_aid,
                        "_businessId": biz_id,
                        "_attributionType": attr_type,
                    }
                    for row in raw_campaigns
                    if isinstance(row, dict)
                ]
                if flush is not None:
                    flush(win_records, start, end, req_start, req_end)
                else:
                    result.extend(win_records)
                window_index += 1
                start = end + timedelta(days=1)
                continue

            report_rows = [
                normalize_report_row(r) for r in client.generate_and_fetch_report(report_type, body)
            ]

            routed, dropped_foreign = _route_ym_business_rows(
                report_rows,
                all_targets,
                primary_account_id=primary_aid,
                ch=ch,
                order_owners_cache=order_owners_cache,
            )
            if dropped_foreign:
                LOGGER.info("ym_united_netting_dropped_foreign_rows", dropped=dropped_foreign)

            win_records = []
            for _, aid in active_targets:
                for row in routed.get(aid, []):
                    win_records.append({**row, "_accountId": aid})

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
        grouped: dict[str, list[dict[str, Any]]] = {}
        for rec in records:
            aid = str(rec.get("_accountId") or account_id)
            grouped.setdefault(aid, []).append(rec)

        formatted_all: list[dict[str, Any]] = []
        for aid, aid_records in grouped.items():
            if table == "raw_ym_finance":
                if parser is parse_united_netting:
                    parsed, bonus_rows, stats = parse_united_netting_with_stats(
                        aid_records, run_id=run_id, account_id=aid
                    )
                    for k in (
                        "read_rows",
                        "accepted_money",
                        "accepted_bonus",
                        "cancelled_money",
                        "filtered_out",
                        "rejected",
                    ):
                        parse_stats[k] += int(stats.get(k) or 0)
                    for rk, rv in (stats.get("rejected_reasons") or {}).items():
                        parse_stats["rejected_reasons"][rk] = parse_stats["rejected_reasons"].get(
                            rk, 0
                        ) + int(rv)
                else:
                    parsed = parser(aid_records, run_id=run_id, account_id=aid)
                    bonus_rows = parse_united_netting_bonuses(
                        aid_records, run_id=run_id, account_id=aid
                    )
                for r in parsed:
                    ev = r.get("day")
                    if isinstance(ev, date) and (
                        parse_stats["min_event_date"] is None or ev < parse_stats["min_event_date"]
                    ):
                        parse_stats["min_event_date"] = ev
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
                            account_id=aid,
                            rows=len(bonus_rows),
                            exc_info=True,
                        )
                formatted_all.extend(_format_finance_rows(parsed, run_id=run_id, account_id=aid))
            else:
                if parser is parse_shows_boost:
                    parsed = parse_shows_boost_campaigns(
                        aid_records,
                        run_id=run_id,
                        account_id=aid,
                        business_id=biz_id,
                        attribution_type=attr_type,
                    )
                else:
                    parsed = parser(aid_records, run_id=run_id, account_id=aid)
                formatted_all.extend(
                    _format_ads_rows(
                        parsed,
                        run_id=run_id,
                        account_id=aid,
                        default_cid=aid_to_cid.get(aid, _campaign_id()),
                        business_id=biz_id,
                        attribution_type=attr_type,
                    )
                )
        return formatted_all

    active_aids_list = [aid for _, aid in active_targets]
    business_meta = {
        "accounts": {aid: {"campaign_id": cid, "status": "success"} for cid, aid in active_targets}
    }

    def _build_ingestion_stats() -> dict[str, Any]:
        return {
            "read_rows": parse_stats["read_rows"],
            "accepted_money": parse_stats["accepted_money"],
            "accepted_bonus": parse_stats["accepted_bonus"],
            "cancelled_money": parse_stats["cancelled_money"],
            "filtered_out": parse_stats["filtered_out"],
            "rejected": parse_stats["rejected"],
            "rejected_reasons": dict(parse_stats["rejected_reasons"]),
        }

    def _netting_success_meta(state: dict[str, Any]) -> dict[str, Any]:
        req_from = state.get("requested_from") or parse_stats["requested_from"]
        req_to = state.get("requested_to") or parse_stats["requested_to"]
        meta: dict[str, Any] = {"ingestion_stats": _build_ingestion_stats()}
        if isinstance(req_from, date):
            meta["requested_from"] = req_from.isoformat()
        if isinstance(req_to, date):
            meta["requested_to"] = req_to.isoformat()
        return meta

    def _empty_netting_guard(ch: Any, state: dict[str, Any]) -> dict[str, Any] | None:
        if table != "raw_ym_finance" or int(state.get("total_inserted") or 0) > 0:
            return None
        req_from = state.get("requested_from") or parse_stats["requested_from"]
        req_to = state.get("requested_to") or parse_stats["requested_to"]
        if not _account_has_orders_or_sales(ch, active_aids_list, req_from, req_to):
            return None
        ingestion_stats = _build_ingestion_stats()
        return {
            "status": "partial",
            "reason": "empty_netting_with_sales",
            "meta": {
                "ingestion_stats": ingestion_stats,
                "requested_from": req_from.isoformat() if isinstance(req_from, date) else None,
                "requested_to": req_to.isoformat() if isinstance(req_to, date) else None,
            },
            "result": {"ingestion_stats": ingestion_stats},
        }

    collect_kwargs: dict[str, Any] = {
        "account_id": lock_aid,
        "watermark": recent,
        "backfill_days": None if recent else safe,
        "retry_kwargs": {"account_id": account_id}
        if (recent and account_id)
        else (
            {"days": safe, **({"account_id": account_id} if account_id else {})}
            if not recent
            else {}
        ),
        "bind_retry_account": account_id is not None,
        "extra_account_ids": active_aids_list if len(active_aids_list) > 1 else None,
        "extra_meta": business_meta if len(active_aids_list) > 1 else None,
    }
    if table == "raw_ym_finance":
        collect_kwargs["skip_watermark_if"] = _empty_netting_guard
        collect_kwargs["success_meta_fn"] = _netting_success_meta

    out = _collect(
        name,
        source,
        table,
        columns,
        fetch,
        parse,
        **collect_kwargs,
    )
    if (
        isinstance(out, dict)
        and recent
        and out.get("status") == "success"
        and len(active_targets) > 1
    ):
        ch = get_ch_client()
        now_wm = datetime.now(UTC)
        for _, aid in active_targets:
            if aid != lock_aid:
                set_watermark(ch, source, aid, now_wm)
    if table == "raw_ym_finance" and isinstance(out, dict):
        out["bonus_rows"] = parse_stats["bonus_rows"]
        out.setdefault("ingestion_stats", _build_ingestion_stats())
        if parse_stats["requested_from"] is not None:
            out.setdefault("requested_from", parse_stats["requested_from"].isoformat())
        if parse_stats["requested_to"] is not None:
            out.setdefault("requested_to", parse_stats["requested_to"].isoformat())
        if parse_stats["min_event_date"] is not None:
            out["min_event_date"] = parse_stats["min_event_date"].isoformat()
    return out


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
    account_id: str | None = None,
    attribution_type: str = "CLICKS",
) -> dict[str, Any]:
    if report_type == "shows-sales":
        return _collect_shows_sales_report(
            name,
            days,
            table,
            columns,
            parser,
            date_from=date_from,
            date_to=date_to,
            account_id=account_id,
        )
    return _collect_business_report(
        name,
        report_type,
        days,
        table,
        columns,
        parser,
        date_from=date_from,
        date_to=date_to,
        account_id=account_id,
        attribution_type=attribution_type,
    )


@shared_task(name="tasks.ym_collect.ym_funnel_recent")
@credentials.marketplace_task("ym")
def ym_funnel_recent(account_id: str | None = None) -> dict[str, Any]:
    return _collect_report(
        "ym_funnel_recent",
        "shows-sales",
        3,
        "raw_ym_funnel",
        FUNNEL_COLUMNS,
        parse_shows_sales,
        account_id=account_id,
    )


@shared_task(name="tasks.ym_collect.ym_funnel_backfill_days")
@credentials.marketplace_task("ym")
def ym_funnel_backfill_days(
    days: int = 14,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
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
        account_id=account_id,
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
def ym_ads_recent(
    account_id: str | None = None, attribution_type: str = "CLICKS"
) -> dict[str, Any]:
    attr_type = _validate_attribution_type(attribution_type)
    return _collect_report(
        "ym_ads_recent",
        "shows-boost",
        3,
        "raw_ym_ads",
        ADS_COLUMNS,
        parse_shows_boost,
        account_id=account_id,
        attribution_type=attr_type,
    )


@shared_task(name="tasks.ym_collect.ym_ads_backfill_days")
@credentials.marketplace_task("ym")
def ym_ads_backfill_days(
    days: int = 30,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
    attribution_type: str = "CLICKS",
) -> dict[str, Any]:
    attr_type = _validate_attribution_type(attribution_type)
    res = _collect_report(
        "ym_ads_backfill_days",
        "shows-boost",
        days,
        "raw_ym_ads",
        ADS_COLUMNS,
        parse_shows_boost,
        date_from=date_from,
        date_to=date_to,
        account_id=account_id,
        attribution_type=attr_type,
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
def ym_backfill_pipeline(
    dataset: str, days: int = 14, account_id: str | None = None
) -> dict[str, Any]:
    """Collect, transform and publish one YM backfill sequentially for the same window."""
    safe_days = max(1, min(days, 730))
    kw = {"account_id": account_id} if account_id is not None else {}
    collectors = {
        "sales": lambda: ym_orders_backfill_days(safe_days, **kw),
        "orders": lambda: ym_orders_backfill_days(safe_days, **kw),
        "funnel": lambda: ym_funnel_backfill_days(safe_days, **kw),
        "finance": lambda: ym_finance_backfill_days(safe_days, **kw),
        "ads": lambda: ym_ads_backfill_days(safe_days, **kw),
    }
    if dataset not in collectors:
        raise ValueError(f"unsupported Yandex Market backfill dataset: {dataset}")
    collection = collectors[dataset]()
    if collection.get("status") not in {"success", "partial"}:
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
def ym_netting_bonuses_month(
    year: int | None = None, month: int | None = None, account_id: str | None = None
) -> dict[str, Any]:
    """Monthly fallback request for united-netting `netting_bonuses` sheet (monthOfYear)."""
    now = datetime.now(UTC)
    target_year = year or now.year
    target_month = month or now.month
    all_targets = _targets(None)
    active_targets = _targets(account_id)
    primary_aid = _primary_account_id()
    client = _client()
    if client is None:
        missing = _missing_ym_keys()
        return {
            "status": "skipped",
            "reason": (
                f"Яндекс Маркет (ym): не заданы обязательные параметры ({', '.join(missing)})"
            ),
        }
    ch = get_ch_client()
    redis_client = get_redis_client()
    lock_aid = account_id or primary_aid
    active_aids_list = [aid for _, aid in active_targets]
    run_id, started = new_run_context()
    total_inserted = 0
    try:
        with lock_scope(
            redis_client,
            source="ym_netting_bonuses",
            account_id=lock_aid,
            ttl_seconds=1800,
            auto_renew=True,
        ) as lock:
            body: dict[str, Any] = {
                "businessId": int(_business_id()),
                "monthOfYear": {"year": target_year, "month": target_month},
            }
            raw_rows = [
                normalize_report_row(r)
                for r in client.generate_and_fetch_report(
                    "united-netting", body, sheet_name="netting_bonuses"
                )
            ]
            lock.ensure_held()
            routed, _ = _route_ym_business_rows(
                raw_rows, all_targets, primary_account_id=primary_aid, ch=ch
            )
            for _, aid in active_targets:
                aid_rows = routed.get(aid, [])
                if not aid_rows:
                    continue
                parsed = parse_united_netting_bonuses(aid_rows, run_id=run_id, account_id=aid)
                if parsed:
                    total_inserted += insert_rows(
                        ch, "raw_ym_netting_bonuses", NETTING_BONUSES_COLUMNS, parsed
                    )
            if total_inserted == 0:
                observe_empty_payload("ym_netting_bonuses")
        meta_ok: dict[str, Any] = {"account_id": lock_aid, "rows": total_inserted}
        if len(active_aids_list) > 1:
            meta_ok["account_ids"] = active_aids_list
        log_task_run(
            ch,
            "tasks.ym_collect.ym_netting_bonuses_month",
            run_id,
            started,
            "success",
            total_inserted,
            "ym_netting_bonuses collected",
            meta=meta_ok,
        )
        return {"status": "success", "rows": total_inserted, "run_id": run_id}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except YmRateLimitError as exc:
        retry_kw: dict[str, Any] = {"year": target_year, "month": target_month}
        if account_id:
            retry_kw["account_id"] = account_id
        return _handle_ym_rate_limit(
            ch,
            redis_client,
            exc=exc,
            task_name="tasks.ym_collect.ym_netting_bonuses_month",
            run_id=run_id,
            started=started,
            source="ym_netting_bonuses",
            account_id=lock_aid,
            total_inserted=total_inserted,
            completed_from=None,
            completed_to=None,
            requested_from=None,
            requested_to=None,
            watermark=False,
            retry_kwargs=retry_kw,
            extra_account_ids=active_aids_list if len(active_aids_list) > 1 else None,
        )
    except Exception as exc:
        log_task_run(
            ch,
            "tasks.ym_collect.ym_netting_bonuses_month",
            run_id,
            started,
            "failed",
            total_inserted,
            str(exc),
            meta={"account_id": lock_aid, "source": "ym_netting_bonuses"},
        )
        raise
    finally:
        client.close()


@shared_task(name="tasks.ym_collect.ym_marketplace_services_collect")
@credentials.marketplace_task("ym")
def ym_marketplace_services_collect(
    days: int = 30,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Collect multi-sheet united-marketplace-services XLSX into raw_ym_marketplace_services."""
    safe_days = max(1, min(days, 365))
    now = datetime.now(UTC)
    end_d = _parse_optional_date(date_to) or now.date()
    start_d = _parse_optional_date(date_from) or (end_d - timedelta(days=safe_days))
    all_targets = _targets(None)
    active_targets = _targets(account_id)
    primary_aid = _primary_account_id()
    client = _client()
    if client is None:
        missing = _missing_ym_keys()
        return {
            "status": "skipped",
            "reason": (
                f"Яндекс Маркет (ym): не заданы обязательные параметры ({', '.join(missing)})"
            ),
        }
    ch = get_ch_client()
    redis_client = get_redis_client()
    lock_aid = account_id or primary_aid
    active_aids_list = [aid for _, aid in active_targets]
    run_id, started = new_run_context()
    total_inserted = 0
    try:
        if not hasattr(client, "generate_and_fetch_multisheet_report"):
            return {"status": "success", "rows": 0, "run_id": run_id}
        with lock_scope(
            redis_client,
            source="ym_marketplace_services",
            account_id=lock_aid,
            ttl_seconds=1800,
            auto_renew=True,
        ) as lock:
            body: dict[str, Any] = {
                "businessId": int(_business_id()),
                "dateFrom": start_d.isoformat(),
                "dateTo": end_d.isoformat(),
            }
            sheets = client.generate_and_fetch_multisheet_report(
                "united-marketplace-services", body
            )
            lock.ensure_held()
            if sheets:
                parsed = parse_united_marketplace_services(
                    sheets, run_id, primary_aid, business_id=_business_id()
                )
                aid_to_cid = {aid: cid for cid, aid in all_targets}
                cid_to_aid = {_normalize_campaign_id(cid): aid for cid, aid in all_targets}
                all_aids = [aid for _, aid in all_targets]
                order_owners = _load_order_owners(ch, parsed, all_aids)
                active_aids = {aid for _, aid in active_targets}
                routed_rows: list[dict[str, Any]] = []
                for row in parsed:
                    # Strictly route by shop_id, NEVER by ad_campaign_id!
                    explicit_shop_ids = _extract_row_campaign_ids(
                        {"campaignId": row.get("shop_id") or ""}
                    )
                    if explicit_shop_ids:
                        matched_cid = next((c for c in explicit_shop_ids if c in cid_to_aid), None)
                        if matched_cid is None:
                            continue
                        target_aid = cid_to_aid[matched_cid]
                        row_shop_id = matched_cid
                        attr_level = "shop"
                    elif row.get("order_id") and int(row["order_id"]) in order_owners:
                        target_aid = order_owners[int(row["order_id"])]
                        row_shop_id = aid_to_cid.get(target_aid, "")
                        attr_level = "shop"
                    else:
                        target_aid = primary_aid
                        row_shop_id = ""
                        attr_level = "business"
                    if target_aid in active_aids:
                        routed_rows.append(
                            {
                                **row,
                                "account_id": target_aid,
                                "shop_id": row_shop_id,
                                "campaign_id": row_shop_id,
                                "attribution_level": attr_level,
                            }
                        )
                if routed_rows:
                    total_inserted = insert_rows(
                        ch, "raw_ym_marketplace_services", MARKETPLACE_SERVICES_COLUMNS, routed_rows
                    )
            if total_inserted == 0:
                observe_empty_payload("ym_marketplace_services")
        svc_meta: dict[str, Any] = {"account_id": lock_aid, "rows": total_inserted}
        if len(active_aids_list) > 1:
            svc_meta["account_ids"] = active_aids_list
        log_task_run(
            ch,
            "tasks.ym_collect.ym_marketplace_services_collect",
            run_id,
            started,
            "success",
            total_inserted,
            "ym_marketplace_services collected",
            meta=svc_meta,
        )
        return {"status": "success", "rows": total_inserted, "run_id": run_id}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except YmRateLimitError as exc:
        retry_kw = {
            "days": safe_days,
            "date_from": start_d.isoformat(),
            "date_to": end_d.isoformat(),
        }
        if account_id:
            retry_kw["account_id"] = account_id
        return _handle_ym_rate_limit(
            ch,
            redis_client,
            exc=exc,
            task_name="tasks.ym_collect.ym_marketplace_services_collect",
            run_id=run_id,
            started=started,
            source="ym_marketplace_services",
            account_id=lock_aid,
            total_inserted=total_inserted,
            completed_from=None,
            completed_to=None,
            requested_from=start_d,
            requested_to=end_d,
            watermark=False,
            retry_kwargs=retry_kw,
            extra_account_ids=active_aids_list if len(active_aids_list) > 1 else None,
        )
    except Exception as exc:
        log_task_run(
            ch,
            "tasks.ym_collect.ym_marketplace_services_collect",
            run_id,
            started,
            "failed",
            total_inserted,
            str(exc),
            meta={"account_id": lock_aid, "source": "ym_marketplace_services"},
        )
        raise
    finally:
        client.close()


def _sync_bonuses_for_window(
    start_d: date, end_d: date, *, account_id: str | None = None
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for yr, mo in _affected_year_months(start_d, end_d):
        try:
            sub = ym_netting_bonuses_month(year=yr, month=mo, account_id=account_id)
            results.append({"year": yr, "month": mo, **(sub if isinstance(sub, dict) else {})})
        except Exception as exc:
            LOGGER.warning(
                "ym_netting_bonuses_month_sync_failed",
                year=yr,
                month=mo,
                account_id=account_id,
                exc_info=True,
            )
            results.append({"year": yr, "month": mo, "status": "failed", "error": str(exc)})
    return results


@shared_task(name="tasks.ym_collect.ym_finance_recent")
@credentials.marketplace_task("ym")
def ym_finance_recent(account_id: str | None = None) -> dict[str, Any]:
    res = _collect_report(
        "ym_finance_recent",
        "united-netting",
        3,
        "raw_ym_finance",
        FINANCE_COLUMNS,
        parse_united_netting,
        account_id=account_id,
    )
    if res.get("status") in {"success", "partial"}:
        try:
            res["services_sync"] = ym_marketplace_services_collect(days=7, account_id=account_id)
        except Exception:
            LOGGER.warning("ym_marketplace_services_recent_sync_failed", exc_info=True)
        today = moscow_today()
        min_ev = _parse_optional_date(res.get("min_event_date"))
        req_from = _parse_optional_date(res.get("requested_from")) or (today - timedelta(days=3))
        req_to = _parse_optional_date(res.get("requested_to")) or today
        win_start = min(req_from, min_ev) if min_ev is not None else req_from
        res["bonuses_months_sync"] = _sync_bonuses_for_window(
            win_start, req_to, account_id=account_id
        )
        if min_ev is not None and (today - min_ev).days > 3:
            trigger_post_backfill_rebuild(3, get_redis_client(), start_day=min_ev)
    return res


@shared_task(name="tasks.ym_collect.ym_finance_backfill_days")
@credentials.marketplace_task("ym")
def ym_finance_backfill_days(
    days: int = 30,
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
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
        account_id=account_id,
    )
    if res.get("status") in {"success", "partial"}:
        try:
            res["services_sync"] = ym_marketplace_services_collect(
                days=days, date_from=date_from, date_to=date_to, account_id=account_id
            )
        except Exception:
            LOGGER.warning("ym_marketplace_services_backfill_sync_failed", exc_info=True)
        start_day = _resolve_backfill_start_day(days, date_from, date_to)
        min_ev = _parse_optional_date(res.get("min_event_date"))
        if min_ev is not None and min_ev < start_day:
            start_day = min_ev
        end_day = _parse_optional_date(date_to) or moscow_today()
        res["bonuses_months_sync"] = _sync_bonuses_for_window(
            start_day, end_day, account_id=account_id
        )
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
def ym_campaigns_snapshot(account_id: str | None = None) -> dict[str, Any]:
    shared_campaigns: list[dict[str, Any]] | None = None
    ch = get_ch_client()

    def run_target(cid: str, aid: str) -> dict[str, Any]:
        def fetch(client: YmClient, _: datetime) -> list[dict[str, Any]]:
            nonlocal shared_campaigns
            if shared_campaigns is None:
                shared_campaigns = client.campaigns()
            return shared_campaigns

        def parse(
            records: list[dict[str, Any]], *, run_id: str, account_id: str
        ) -> list[dict[str, Any]]:
            import json

            matched = [r for r in records if str(r.get("id")) == cid]
            for r in matched:
                ptype = str(r.get("placementType") or "").strip()
                if ptype:
                    with contextlib.suppress(Exception):
                        ensure_ym_account_registered(
                            ch,
                            account_id,
                            organization_id=credentials.organization_id("ym"),
                            placement_type=ptype,
                        )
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
                for r in matched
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
            fetch,
            parse,
            account_id=aid,
            campaign_id=cid,
        )

    return _run_for_targets(account_id, run_target)


@shared_task(name="tasks.ym_collect.ym_bids_snapshot")
@credentials.marketplace_task("ym")
def ym_bids_snapshot() -> dict[str, Any]:
    primary_aid = _primary_account_id()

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
        account_id=primary_aid,
    )
