"""Yandex Market Partner API collection and backfill tasks."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.collection import insert_rows
from app.utils.locking import LockNotAcquiredError, lock_scope
from app.utils.metrics import observe_empty_payload
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context
from app.utils.watermarks import get_watermark, set_watermark

from collectors.ym.client import YmClient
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
    parse_united_netting,
)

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
) -> dict[str, Any]:
    resolved_account = account_id or _account_id()
    task_name = f"tasks.ym_collect.{name}"
    run_id, started = new_run_context()
    client = _client()
    if client is None:
        return {"status": "skipped", "reason": "missing Yandex Market credentials"}
    ch = get_ch_client()
    try:
        with lock_scope(
            get_redis_client(),
            source=source,
            account_id=resolved_account,
            ttl_seconds=1800,
            auto_renew=True,
        ) as lock:
            now = datetime.now(UTC)
            records = fetch(client, now)
            lock.ensure_held()
            if table not in {
                "raw_ym_campaigns",
                "dim_ad_campaign",
                "raw_ym_offer_mappings",
                "raw_ym_tariff_quotes",
            }:
                records = _with_product_ids(
                    client, records, ch_client=ch, account_id=resolved_account
                )
            rows = parse(records, run_id=run_id, account_id=resolved_account)
            if not rows:
                observe_empty_payload(source)
            inserted = insert_rows(ch, table, columns, rows)
            lock.ensure_held()
            if watermark:
                set_watermark(ch, source, resolved_account, now)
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
    except Exception as exc:
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "failed",
            0,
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
    "amount",
    "payout",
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


def _orders(days: int, *, recent: bool = False) -> dict[str, Any]:
    safe = max(1, min(days, 365))
    run_id, started = new_run_context()
    client = _client()
    if client is None:
        return {"status": "skipped", "reason": "missing Yandex Market credentials"}
    ch = get_ch_client()
    source = "ym_orders"
    task_name = (
        "tasks.ym_collect.ym_orders_recent"
        if recent
        else "tasks.ym_collect.ym_orders_backfill_days"
    )
    try:
        with lock_scope(
            get_redis_client(),
            source=source,
            account_id=_account_id(),
            ttl_seconds=1800,
            auto_renew=True,
        ) as lock:
            now = datetime.now(UTC)
            start = (
                get_watermark(ch, source, _account_id()).date()
                if recent
                else now.date() - timedelta(days=safe)
            )
            start = max(date(2022, 1, 1), min(start, now.date()))
            records = client.orders(
                _business_id(), start, now.date(), updated=recent, campaign_id=_campaign_id()
            )
            lock.ensure_held()
            records = [
                r for r in records if str(r.get("campaignId", _campaign_id())) == _campaign_id()
            ]
            records = _with_product_ids(client, records, ch_client=ch, account_id=_account_id())
            rows = parse_orders(records, run_id=run_id, account_id=_account_id())
            inserted = insert_rows(ch, "raw_ym_orders", ORDER_COLUMNS, rows)
            lock.ensure_held()
            delivered = [row for row in rows if row["status"] == "DELIVERED"]
            insert_rows(ch, "raw_ym_delivered_snapshots", ORDER_COLUMNS, delivered)
            lock.ensure_held()
            if recent:
                set_watermark(ch, source, _account_id(), now)
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "success",
            inserted,
            "ym orders collected",
            meta={
                "account_id": _account_id(),
                "from": start.isoformat(),
                "to": now.date().isoformat(),
                "published": False,
                "rows": inserted,
            },
        )
        return {"status": "success", "rows": inserted, "days": safe, "run_id": run_id}
    except LockNotAcquiredError:
        return {"status": "skipped", "reason": "lock_not_acquired"}
    except Exception as exc:
        log_task_run(
            ch,
            task_name,
            run_id,
            started,
            "failed",
            0,
            str(exc),
            meta={"account_id": _account_id(), "source": source},
        )
        raise
    finally:
        client.close()


@shared_task(name="tasks.ym_collect.ym_orders_recent")
@credentials.marketplace_task("ym")
def ym_orders_recent() -> dict[str, Any]:
    return _orders(30, recent=True)


@shared_task(name="tasks.ym_collect.ym_orders_backfill_days")
@credentials.marketplace_task("ym")
def ym_orders_backfill_days(days: int = 14) -> dict[str, Any]:
    orders = _orders(days)
    if orders.get("status") != "success":
        return orders
    stats = _order_stats(days, recent=False)
    return {**orders, "stats_rows": stats.get("rows", 0), "stats_status": stats.get("status")}


def _order_stats(days: int, *, recent: bool) -> dict[str, Any]:
    def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        start = (
            get_watermark(
                get_ch_client(),
                "ym_order_stats",
                _account_id(),
                initial_days=max(days, 30),
            )
            - timedelta(days=2)
            if recent
            else now - timedelta(days=max(1, min(days, 365)))
        )
        start = min(start, now)
        while start <= now:
            end = min(start + timedelta(days=29), now)
            records.extend(client.stats_orders(_campaign_id(), start, end))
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
def ym_order_stats_backfill_days(days: int = 14) -> dict[str, Any]:
    return _order_stats(days, recent=False)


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
            if not offer_id or not isinstance(dimensions, dict) or not isinstance(price, dict):
                continue
            values = {key: dimensions.get(key) for key in ("length", "width", "height", "weight")}
            if (
                not category
                or not price.get("value")
                or not all(isinstance(v, (int, float)) and v > 0 for v in values.values())
            ):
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


def _collect_report(
    name: str, report_type: str, days: int, table: str, columns: list[str], parser: Any
) -> dict[str, Any]:
    safe = max(1, min(days, 730))

    def fetch(client: YmClient, now: datetime) -> list[dict[str, Any]]:
        if report_type == "shows-boost":
            shops = [
                r for r in client.campaigns() if _campaign_business_id(r) == int(_business_id())
            ]
            if len(shops) != 1 or str(shops[0].get("id")) != _campaign_id():
                raise ValueError(
                    "shows-boost report is business-wide; "
                    "cannot attribute it to one of multiple shops"
                )
        source = f"ym_{name.split('_')[1]}"
        if name.endswith("recent"):
            wm = get_watermark(get_ch_client(), source, _account_id(), initial_days=max(safe, 30))
            start = (wm - timedelta(days=2)).date()
        else:
            start = (now - timedelta(days=safe)).date()
        start = max(date(2022, 1, 1), min(start, now.date()))
        result: list[dict[str, Any]] = []
        while start <= now.date():
            end = min(start + timedelta(days=29), now.date())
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
            result.extend(
                {**row, "_campaignId": _campaign_id()}
                for row in report_rows
                if str(row.get("partnerId") or row.get("campaignId", _campaign_id()))
                == _campaign_id()
            )
            start = end + timedelta(days=1)
        return result

    def parse(
        records: list[dict[str, Any]], *, run_id: str, account_id: str
    ) -> list[dict[str, Any]]:
        parsed = parser(records, run_id=run_id, account_id=account_id)
        if table == "raw_ym_finance":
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
                    "cost": row.get("amount", 0.0),
                    "orders": row.get("orders", 0),
                    "revenue": row.get("revenue", 0.0),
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
    return _collect(
        name,
        f"ym_{name.split('_')[1]}",
        table,
        columns,
        fetch,
        parse,
        watermark=recent,
    )


@shared_task(name="tasks.ym_collect.ym_funnel_recent")
@credentials.marketplace_task("ym")
def ym_funnel_recent() -> dict[str, Any]:
    return _collect_report(
        "ym_funnel_recent", "shows-sales", 3, "raw_ym_funnel", FUNNEL_COLUMNS, parse_shows_sales
    )


@shared_task(name="tasks.ym_collect.ym_funnel_backfill_days")
@credentials.marketplace_task("ym")
def ym_funnel_backfill_days(days: int = 14) -> dict[str, Any]:
    return _collect_report(
        "ym_funnel_backfill_days",
        "shows-sales",
        days,
        "raw_ym_funnel",
        FUNNEL_COLUMNS,
        parse_shows_sales,
    )


@shared_task(name="tasks.ym_collect.ym_ads_recent")
@credentials.marketplace_task("ym")
def ym_ads_recent() -> dict[str, Any]:
    return _collect_report(
        "ym_ads_recent", "shows-boost", 3, "raw_ym_ads", ADS_COLUMNS, parse_shows_boost
    )


@shared_task(name="tasks.ym_collect.ym_ads_backfill_days")
@credentials.marketplace_task("ym")
def ym_ads_backfill_days(days: int = 30) -> dict[str, Any]:
    return _collect_report(
        "ym_ads_backfill_days", "shows-boost", days, "raw_ym_ads", ADS_COLUMNS, parse_shows_boost
    )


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


@shared_task(name="tasks.ym_collect.ym_finance_recent")
@credentials.marketplace_task("ym")
def ym_finance_recent() -> dict[str, Any]:
    return _collect_report(
        "ym_finance_recent",
        "united-netting",
        3,
        "raw_ym_finance",
        FINANCE_COLUMNS,
        parse_united_netting,
    )


@shared_task(name="tasks.ym_collect.ym_finance_backfill_days")
@credentials.marketplace_task("ym")
def ym_finance_backfill_days(days: int = 30) -> dict[str, Any]:
    return _collect_report(
        "ym_finance_backfill_days",
        "united-netting",
        days,
        "raw_ym_finance",
        FINANCE_COLUMNS,
        parse_united_netting,
    )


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
