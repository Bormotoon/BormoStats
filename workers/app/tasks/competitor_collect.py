"""Competitor product data collection, crawl observability, and mart build tasks."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from app.sql.loader import load_sql
from app.utils.celery_helpers import shared_task
from app.utils.collection import insert_rows
from app.utils.runtime import get_ch_client, log_task_run, new_run_context

from collectors.competitor.client import WbPublicApiClient
from collectors.competitor.errors import CompetitorFetchError
from collectors.competitor.ozon_client import OzonPublicApiClient
from collectors.competitor.ozon_parser import parse_ozon_product_cards
from collectors.competitor.pacing import (
    is_competitor_crawl_logging_enabled,
    is_competitor_parsing_enabled,
)
from collectors.competitor.parsers import parse_wb_product_cards, parse_wb_search_results

LOGGER = structlog.get_logger(__name__)

RAW_COMPETITOR_PRODUCTS_COLUMNS = [
    "run_id",
    "marketplace",
    "product_id",
    "name",
    "brand",
    "category_id",
    "category_name",
    "supplier_id",
    "supplier_name",
    "rating",
    "review_count",
    "payload",
    "updated_at",
]

RAW_COMPETITOR_PRICES_COLUMNS = [
    "run_id",
    "marketplace",
    "product_id",
    "price_rub",
    "price_wallet_rub",
    "price_wallet_kind",
    "price_old_rub",
    "sale_percent",
    "in_stock",
    "source_tier",
    "snapshot_ts",
    "payload",
]

RAW_COMPETITOR_SEARCH_COLUMNS = [
    "run_id",
    "marketplace",
    "query",
    "search_page",
    "position",
    "product_id",
    "price_rub",
    "snapshot_ts",
    "ingested_at",
]

RAW_COMPETITOR_CRAWL_RUNS_COLUMNS = [
    "run_id",
    "marketplace",
    "task_name",
    "source_tier",
    "started_at",
    "finished_at",
    "duration_ms",
    "requested_count",
    "succeeded_count",
    "failed_count",
    "status",
    "error_counts_json",
    "warnings_json",
]

RAW_COMPETITOR_CRAWL_LOGS_COLUMNS = [
    "ts",
    "run_id",
    "marketplace",
    "source_tier",
    "target_type",
    "target_id",
    "http_status",
    "outcome",
    "latency_ms",
    "items_extracted",
    "message",
]


def _record_crawl_observability(
    ch_client: Any,
    *,
    run_id: str,
    marketplace: str,
    task_name: str,
    source_tier: str,
    started_at: datetime,
    requested_count: int,
    succeeded_count: int,
    failed_count: int,
    status: str,
    error_counts: dict[str, int],
    warnings: list[str] | None = None,
    events: list[dict[str, Any]] | None = None,
) -> None:
    """Persist crawl run stats (always) and detailed per-target logs (opt-in)."""
    finished_at = datetime.now(UTC)
    start_dt = started_at if started_at.tzinfo is not None else started_at.replace(tzinfo=UTC)
    duration_ms = max(0, int((finished_at - start_dt).total_seconds() * 1000))

    run_row = {
        "run_id": run_id,
        "marketplace": marketplace,
        "task_name": task_name,
        "source_tier": source_tier,
        "started_at": start_dt,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "requested_count": requested_count,
        "succeeded_count": succeeded_count,
        "failed_count": failed_count,
        "status": status,
        "error_counts_json": json.dumps(error_counts, ensure_ascii=False, sort_keys=True),
        "warnings_json": json.dumps(warnings or [], ensure_ascii=False),
    }
    try:
        insert_rows(
            ch_client,
            "raw_competitor_crawl_runs",
            RAW_COMPETITOR_CRAWL_RUNS_COLUMNS,
            [run_row],
        )
    except Exception:
        LOGGER.warning(
            "competitor_crawl_run_persist_failed", marketplace=marketplace, exc_info=True
        )

    if events and is_competitor_crawl_logging_enabled():
        log_rows = [
            {
                "ts": ev.get("ts") or finished_at,
                "run_id": run_id,
                "marketplace": marketplace,
                "source_tier": source_tier,
                "target_type": str(ev.get("target_type") or "product"),
                "target_id": str(ev.get("target_id") or ""),
                "http_status": int(ev.get("http_status") or 0),
                "outcome": str(ev.get("outcome") or "ok"),
                "latency_ms": int(ev.get("latency_ms") or 0),
                "items_extracted": int(ev.get("items_extracted") or 0),
                "message": str(ev.get("message") or "")[:300],
            }
            for ev in events
        ]
        try:
            insert_rows(
                ch_client,
                "raw_competitor_crawl_logs",
                RAW_COMPETITOR_CRAWL_LOGS_COLUMNS,
                log_rows,
            )
        except Exception:
            LOGGER.warning(
                "competitor_crawl_logs_persist_failed",
                marketplace=marketplace,
                exc_info=True,
            )


def _derive_run_status(succeeded: int, failed: int, error_counts: dict[str, int]) -> str:
    if failed == 0:
        return "success"
    if succeeded > 0:
        return "partial"
    if "challenge_required" in error_counts:
        return "challenge_required"
    if "rate_limited" in error_counts:
        return "rate_limited"
    if "transport_down" in error_counts:
        return "transport_down"
    return "failed"


def _load_tracked_ids(ch_client: Any, marketplace: str, env_var: str) -> list[int]:
    """Load positive integer product IDs from dim_product (String) and env override."""
    seen: set[int] = set()

    try:
        rows = ch_client.query(
            "SELECT DISTINCT product_id FROM dim_product FINAL WHERE marketplace = {mp:String}",
            parameters={"mp": marketplace},
        )
        for row in rows.result_rows:
            val = row[0]
            if val is None:
                continue
            val_str = str(val).strip()
            if val_str.isdigit():
                pid = int(val_str)
                if pid > 0:
                    seen.add(pid)
    except Exception:
        LOGGER.warning(
            "competitor_load_tracked_ids_failed",
            marketplace=marketplace,
            exc_info=True,
        )

    override = os.getenv(env_var, "")
    if override:
        for part in override.split(","):
            part = part.strip()
            if part.isdigit():
                pid = int(part)
                if pid > 0:
                    seen.add(pid)

    return sorted(seen)


def _load_tracked_nm_ids(ch_client: Any) -> list[int]:
    """Load tracked product nm_ids from dim_product and env override."""
    return _load_tracked_ids(ch_client, "wb", "COMPETITOR_TRACKED_NM_IDS")


def _load_tracked_ozon_ids(ch_client: Any) -> list[int]:
    """Load tracked Ozon product IDs from dim_product and env override."""
    return _load_tracked_ids(ch_client, "ozon", "COMPETITOR_TRACKED_OZON_IDS")


def _load_tracked_keywords() -> list[str]:
    """Load tracked search keywords from env."""
    raw = os.getenv("COMPETITOR_TRACKED_KEYWORDS", "")
    if not raw:
        return []
    return [kw.strip() for kw in raw.split(",") if kw.strip()]


@shared_task(name="tasks.competitor_collect.wb_product_cards")
def wb_product_cards() -> dict[str, object]:
    """Collect product card data from WB public API for tracked nm_ids."""
    if not is_competitor_parsing_enabled():
        return {"status": "skipped", "reason": "competitor_parsing_disabled"}

    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    nm_ids = _load_tracked_nm_ids(ch_client)

    if not nm_ids:
        return {"status": "skipped", "reason": "no_tracked_products"}

    client = WbPublicApiClient()
    events: list[dict[str, Any]] = []
    error_counts: dict[str, int] = {}
    t0 = time.monotonic()
    try:
        try:
            raw_cards = client.product_cards(nm_ids)
            product_rows, price_rows = parse_wb_product_cards(
                raw_cards, run_id, source_tier=client.source_tier
            )
            events.append(
                {
                    "target_type": "product_batch",
                    "target_id": f"{len(nm_ids)}_ids",
                    "http_status": 200,
                    "outcome": "ok",
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                    "items_extracted": len(product_rows),
                    "message": "",
                }
            )
        except CompetitorFetchError as err:
            error_counts[err.code.value] = 1
            events.append(
                {
                    "target_type": "product_batch",
                    "target_id": f"{len(nm_ids)}_ids",
                    "http_status": err.status_code or 0,
                    "outcome": err.code.value,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                    "items_extracted": 0,
                    "message": str(err)[:300],
                }
            )
            product_rows, price_rows = [], []

        total = 0
        if product_rows:
            total += insert_rows(
                ch_client,
                "raw_competitor_products",
                RAW_COMPETITOR_PRODUCTS_COLUMNS,
                product_rows,
            )
        if price_rows:
            total += insert_rows(
                ch_client,
                "raw_competitor_prices",
                RAW_COMPETITOR_PRICES_COLUMNS,
                price_rows,
            )

        succeeded = len(product_rows)
        failed = max(0, len(nm_ids) - succeeded) if error_counts else 0
        status = _derive_run_status(succeeded, failed, error_counts)

        _record_crawl_observability(
            ch_client,
            run_id=run_id,
            marketplace="wb",
            task_name="tasks.competitor_collect.wb_product_cards",
            source_tier=client.source_tier,
            started_at=started_at,
            requested_count=len(nm_ids),
            succeeded_count=succeeded,
            failed_count=failed,
            status=status,
            error_counts=error_counts,
            events=events,
        )

        log_task_run(
            ch_client,
            "tasks.competitor_collect.wb_product_cards",
            run_id,
            started_at,
            status,
            total,
            f"tracked={len(nm_ids)} products={len(product_rows)} prices={len(price_rows)}",
        )
        return {"status": status, "rows": total, "error_counts": error_counts}
    finally:
        client.close()


@shared_task(name="tasks.competitor_collect.wb_search_results")
def wb_search_results() -> dict[str, object]:
    """Search WB catalog for tracked keywords and store results."""
    if not is_competitor_parsing_enabled():
        return {"status": "skipped", "reason": "competitor_parsing_disabled"}

    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    keywords = _load_tracked_keywords()

    if not keywords:
        return {"status": "skipped", "reason": "no_tracked_keywords"}

    client = WbPublicApiClient()
    total = 0
    succeeded = 0
    failed = 0
    error_counts: dict[str, int] = {}
    events: list[dict[str, Any]] = []
    try:
        for keyword in keywords:
            t0 = time.monotonic()
            try:
                raw_results = client.search(keyword)
                search_rows = parse_wb_search_results(raw_results, run_id, keyword, 1)
                if search_rows:
                    total += insert_rows(
                        ch_client,
                        "raw_competitor_search",
                        RAW_COMPETITOR_SEARCH_COLUMNS,
                        search_rows,
                    )
                succeeded += 1
                events.append(
                    {
                        "target_type": "keyword",
                        "target_id": keyword,
                        "http_status": 200,
                        "outcome": "ok",
                        "latency_ms": int((time.monotonic() - t0) * 1000),
                        "items_extracted": len(search_rows),
                        "message": "",
                    }
                )
            except CompetitorFetchError as err:
                failed += 1
                code = err.code.value
                error_counts[code] = error_counts.get(code, 0) + 1
                events.append(
                    {
                        "target_type": "keyword",
                        "target_id": keyword,
                        "http_status": err.status_code or 0,
                        "outcome": code,
                        "latency_ms": int((time.monotonic() - t0) * 1000),
                        "items_extracted": 0,
                        "message": str(err)[:300],
                    }
                )
                if err.code.should_halt_batch:
                    break

        status = _derive_run_status(succeeded, failed, error_counts)
        _record_crawl_observability(
            ch_client,
            run_id=run_id,
            marketplace="wb",
            task_name="tasks.competitor_collect.wb_search_results",
            source_tier=client.source_tier,
            started_at=started_at,
            requested_count=len(keywords),
            succeeded_count=succeeded,
            failed_count=failed,
            status=status,
            error_counts=error_counts,
            events=events,
        )

        log_task_run(
            ch_client,
            "tasks.competitor_collect.wb_search_results",
            run_id,
            started_at,
            status,
            total,
            f"keywords={len(keywords)} rows={total}",
        )
        return {"status": status, "rows": total, "error_counts": error_counts}
    finally:
        client.close()


_MARTS_DIR = Path(__file__).resolve().parents[1] / "sql" / "marts"


def _load(name: str) -> str:
    return load_sql(_MARTS_DIR, name)


@shared_task(name="tasks.competitor_collect.ozon_product_cards")
def ozon_product_cards() -> dict[str, object]:
    """Collect product card data from Ozon public API for tracked product ids."""
    if not is_competitor_parsing_enabled():
        return {"status": "skipped", "reason": "competitor_parsing_disabled"}

    run_id, started_at = new_run_context()
    ch_client = get_ch_client()
    ozon_ids = _load_tracked_ozon_ids(ch_client)

    if not ozon_ids:
        return {"status": "skipped", "reason": "no_tracked_products"}

    client = OzonPublicApiClient()
    warnings: list[str] = []
    if client.source_tier != "public_curl_cffi":
        warnings.append("curl_cffi_not_installed:using_httpx_fallback")

    try:
        raw_cards, events, error_counts = client.fetch_cards_with_events(ozon_ids)
        product_rows, price_rows = parse_ozon_product_cards(
            raw_cards, run_id, source_tier=client.source_tier
        )

        total = 0
        if product_rows:
            total += insert_rows(
                ch_client,
                "raw_competitor_products",
                RAW_COMPETITOR_PRODUCTS_COLUMNS,
                product_rows,
            )
        if price_rows:
            total += insert_rows(
                ch_client,
                "raw_competitor_prices",
                RAW_COMPETITOR_PRICES_COLUMNS,
                price_rows,
            )

        succeeded = len(product_rows)
        failed = sum(error_counts.values())
        status = _derive_run_status(succeeded, failed, error_counts)

        _record_crawl_observability(
            ch_client,
            run_id=run_id,
            marketplace="ozon",
            task_name="tasks.competitor_collect.ozon_product_cards",
            source_tier=client.source_tier,
            started_at=started_at,
            requested_count=len(ozon_ids),
            succeeded_count=succeeded,
            failed_count=failed,
            status=status,
            error_counts=error_counts,
            warnings=warnings,
            events=events,
        )

        log_task_run(
            ch_client,
            "tasks.competitor_collect.ozon_product_cards",
            run_id,
            started_at,
            status,
            total,
            f"tracked={len(ozon_ids)} products={len(product_rows)} prices={len(price_rows)}",
        )
        return {
            "status": status,
            "rows": total,
            "source_tier": client.source_tier,
            "error_counts": error_counts,
        }
    finally:
        client.close()


@shared_task(name="tasks.competitor_collect.build_marts")
def build_marts() -> dict[str, object]:
    """Build competitor analytics marts (category daily, product daily)."""
    run_id, started_at = new_run_context()
    ch_client = get_ch_client()

    try:
        ch_client.command(
            "ALTER TABLE mrt_competitor_daily DELETE "
            "WHERE day >= toDate(now(), 'Europe/Moscow') - 2",
            settings={"mutations_sync": 2},
        )
        ch_client.command(
            "ALTER TABLE mrt_competitor_category_daily DELETE "
            "WHERE day = toDate(now(), 'Europe/Moscow')",
            settings={"mutations_sync": 2},
        )
        ch_client.command(
            "ALTER TABLE mrt_competitor_keyword_daily DELETE "
            "WHERE day = toDate(now(), 'Europe/Moscow')",
            settings={"mutations_sync": 2},
        )

        ch_client.command(_load("mrt_competitor_daily.sql"), parameters={"days": 2})
        ch_client.command(_load("mrt_competitor_category_daily.sql"))
        ch_client.command(_load("mrt_competitor_keyword_daily.sql"))

        log_task_run(
            ch_client,
            "tasks.competitor_collect.build_marts",
            run_id,
            started_at,
            "success",
            0,
            "marts built",
        )
        return {"status": "success"}
    except Exception as exc:
        log_task_run(
            ch_client,
            "tasks.competitor_collect.build_marts",
            run_id,
            started_at,
            "failed",
            0,
            str(exc),
        )
        raise


@shared_task(name="tasks.competitor_collect.ym_public_snapshot")
def ym_public_snapshot() -> dict[str, object]:
    """Collect Yandex Market public competitor snapshot via SSR/JSON-LD."""
    if not is_competitor_parsing_enabled():
        return {"status": "skipped", "reason": "competitor_parsing_disabled"}

    from collectors.competitor.ym import YmPublicClient, parse_ym_page_with_status

    ids = [s.strip() for s in os.getenv("COMPETITOR_TRACKED_YM_IDS", "").split(",") if s.strip()]
    queries = _load_tracked_keywords()
    if not ids and not queries:
        return {"status": "skipped", "reason": "no_tracked_products_or_queries"}

    run_id, started = new_run_context()
    ch = get_ch_client()
    client = YmPublicClient()
    targets = [(sku, "") for sku in ids] + [("", q) for q in queries]
    total = 0
    succeeded = 0
    failed = 0
    error_counts: dict[str, int] = {}
    warnings: list[str] = []
    events: list[dict[str, Any]] = []

    for sku, query in targets:
        t0 = time.monotonic()
        target_type = "keyword" if query else "product"
        target_id = query or sku
        try:
            html = client.page(sku=sku, query=query)
            parse_status, products, prices, positions = parse_ym_page_with_status(
                html,
                run_id,
                query=query,
                source_tier=client.source_tier,
            )
            if parse_status.value == "ok_ldjson_only":
                warnings.append(f"ldjson_fallback:{target_id}")
            for table, columns, rows in zip(
                ("raw_competitor_products", "raw_competitor_prices", "raw_competitor_search"),
                (
                    RAW_COMPETITOR_PRODUCTS_COLUMNS,
                    RAW_COMPETITOR_PRICES_COLUMNS,
                    RAW_COMPETITOR_SEARCH_COLUMNS,
                ),
                (products, prices, positions),
                strict=True,
            ):
                total += insert_rows(ch, table, columns, rows)
            succeeded += 1
            events.append(
                {
                    "target_type": target_type,
                    "target_id": target_id,
                    "http_status": 200,
                    "outcome": parse_status.value,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                    "items_extracted": len(products),
                    "message": "",
                }
            )
        except CompetitorFetchError as err:
            failed += 1
            code = err.code.value
            error_counts[code] = error_counts.get(code, 0) + 1
            events.append(
                {
                    "target_type": target_type,
                    "target_id": target_id,
                    "http_status": err.status_code or 0,
                    "outcome": code,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                    "items_extracted": 0,
                    "message": str(err)[:300],
                }
            )
            if err.code.should_halt_batch:
                break

    status = _derive_run_status(succeeded, failed, error_counts)
    _record_crawl_observability(
        ch,
        run_id=run_id,
        marketplace="ym",
        task_name="tasks.competitor_collect.ym_public_snapshot",
        source_tier=client.source_tier,
        started_at=started,
        requested_count=len(targets),
        succeeded_count=succeeded,
        failed_count=failed,
        status=status,
        error_counts=error_counts,
        warnings=warnings,
        events=events,
    )
    log_task_run(
        ch,
        "tasks.competitor_collect.ym_public_snapshot",
        run_id,
        started,
        status,
        total,
        f"Market public snapshot targets={len(targets)} succeeded={succeeded} failed={failed}",
    )
    return {"status": status, "rows": total, "error_counts": error_counts}
