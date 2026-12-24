"""Ingestion endpoints for the browser extension.

Each request is validated as a whole (422 lists every invalid item, nothing is
written), checked against the caller's accounts and written with one bulk INSERT.
Re-sending the same batch is harmless: the target tables are ReplacingMergeTree
keyed by the natural observation key, so duplicates collapse on merge.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AuthContext, CatalogWriteAuth
from app.core.deps import ChClientDependency
from app.models.extension import (
    MAX_EXTENSION_BATCH,
    CompetitorPrice,
    ExtensionIngestResult,
    SerpPosition,
)
from app.services.tenancy import ensure_account_access
from clickhouse_connect.driver import Client
from fastapi import APIRouter, Body, Header, status

from collectors.competitor.pacing import is_competitor_crawl_logging_enabled

router = APIRouter(prefix="/extension", tags=["extension"], responses=API_ERROR_RESPONSES)

BatchIdHeader = Annotated[uuid.UUID | None, Header(alias="X-Batch-Id")]


def _check_accounts(ch: Client, auth: AuthContext, accounts: set[tuple[str, str]]) -> None:
    for marketplace, account_id in sorted(accounts):
        ensure_account_access(ch, auth.organization_id, marketplace, account_id)


@router.post("/positions", status_code=status.HTTP_201_CREATED)
def receive_positions(
    body: Annotated[list[SerpPosition], Body(min_length=1, max_length=MAX_EXTENSION_BATCH)],
    ch: ChClientDependency,
    auth: CatalogWriteAuth,
    x_batch_id: BatchIdHeader = None,
) -> ExtensionIngestResult:
    batch_id = x_batch_id or uuid.uuid4()
    _check_accounts(ch, auth, {(item.marketplace, item.account_id) for item in body})
    ch.insert(
        "raw_serp_positions",
        [
            [
                batch_id,
                item.account_id,
                item.marketplace,
                item.keyword,
                item.product_id,
                item.position,
                item.search_ts,
                item.organic_position,
                item.ad_position,
                1 if item.is_promoted else 0,
                json.dumps(
                    [comp.model_dump() for comp in item.competitor_positions],
                    ensure_ascii=False,
                )
                if item.competitor_positions
                else "[]",
            ]
            for item in body
        ],
        column_names=[
            "run_id",
            "account_id",
            "marketplace",
            "keyword",
            "product_id",
            "position",
            "search_ts",
            "organic_position",
            "ad_position",
            "is_promoted",
            "competitor_positions_json",
        ],
    )
    return ExtensionIngestResult(inserted=len(body), batch_id=batch_id)


@router.post("/competitor-price", status_code=status.HTTP_201_CREATED)
def receive_competitor_price(
    body: Annotated[list[CompetitorPrice], Body(min_length=1, max_length=MAX_EXTENSION_BATCH)],
    ch: ChClientDependency,
    auth: CatalogWriteAuth,
    x_batch_id: BatchIdHeader = None,
) -> ExtensionIngestResult:
    batch_id = x_batch_id or uuid.uuid4()
    _check_accounts(ch, auth, {(item.marketplace, item.account_id) for item in body})
    ch.insert(
        "raw_competitor_price_tracker",
        [
            [
                batch_id,
                item.account_id,
                item.marketplace,
                item.competitor_product_id,
                item.competitor_name,
                item.price_rub,
                item.price_with_discount_rub,
                1 if item.in_stock else 0,
                item.tracked_product_id,
                item.snapshot_ts,
            ]
            for item in body
        ],
        column_names=[
            "run_id",
            "account_id",
            "marketplace",
            "competitor_product_id",
            "competitor_name",
            "price_rub",
            "price_with_discount_rub",
            "in_stock",
            "tracked_product_id",
            "snapshot_ts",
        ],
    )

    # Mirror numeric product prices into raw_competitor_prices with source_tier='browser_extension'
    # and record crawl observability stats/logs (best-effort; never breaks tracker ingest).
    now = datetime.now(UTC)
    price_rows = []
    by_mp: dict[str, list[CompetitorPrice]] = defaultdict(list)
    for item in body:
        by_mp[item.marketplace].append(item)
        if item.competitor_product_id.isdigit():
            wallet_rub = item.price_wallet_rub
            wallet_kind = item.price_wallet_kind
            if (
                wallet_rub is None
                and item.price_with_discount_rub is not None
                and 0 < item.price_with_discount_rub < item.price_rub
            ):
                wallet_rub = item.price_with_discount_rub
                wallet_kind = wallet_kind or {
                    "wb": "wb_wallet",
                    "ozon": "ozon_card",
                    "ym": "yandex_pay",
                }.get(item.marketplace, "")
            old_rub = item.price_old_rub or 0.0
            sale_pct = (
                max(0, min(99, round((1.0 - item.price_rub / old_rub) * 100)))
                if old_rub > item.price_rub > 0
                else 0
            )
            price_rows.append(
                [
                    str(batch_id),
                    item.marketplace,
                    int(item.competitor_product_id),
                    item.price_rub,
                    wallet_rub,
                    wallet_kind if wallet_rub is not None else "",
                    old_rub,
                    sale_pct,
                    1 if item.in_stock else 0,
                    "browser_extension",
                    item.snapshot_ts or now,
                    json.dumps(
                        {
                            "source": "browser_extension",
                            "competitor_name": item.competitor_name,
                        },
                        ensure_ascii=False,
                    ),
                ]
            )

    if price_rows:
        with contextlib.suppress(Exception):
            ch.insert(
                "raw_competitor_prices",
                price_rows,
                column_names=[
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
                ],
            )

    run_rows = [
        [
            str(batch_id),
            mp,
            "extension.competitor_price",
            "browser_extension",
            now,
            now,
            0,
            len(items),
            len(items),
            0,
            "success",
            "{}",
            "[]",
        ]
        for mp, items in by_mp.items()
    ]
    if run_rows:
        with contextlib.suppress(Exception):
            ch.insert(
                "raw_competitor_crawl_runs",
                run_rows,
                column_names=[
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
                ],
            )

    if is_competitor_crawl_logging_enabled():
        log_rows = [
            [
                item.snapshot_ts or now,
                str(batch_id),
                item.marketplace,
                "browser_extension",
                "product",
                item.competitor_product_id,
                200,
                "ok",
                0,
                1,
                "",
            ]
            for item in body
        ]
        with contextlib.suppress(Exception):
            ch.insert(
                "raw_competitor_crawl_logs",
                log_rows,
                column_names=[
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
                ],
            )

    return ExtensionIngestResult(inserted=len(body), batch_id=batch_id)
