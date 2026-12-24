"""Competitor crawl statistics, opt-in crawl logs, and review signals API."""

from __future__ import annotations

import json
from typing import Any

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import ViewerAuth
from app.core.deps import ChClientDependency
from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from collectors.competitor.pacing import get_competitor_observability_settings
from collectors.competitor.review_signals import analyze_review_signals

router = APIRouter(
    prefix="/competitors",
    tags=["competitors"],
    responses=API_ERROR_RESPONSES,
)


class ReviewSignalsRequest(BaseModel):
    reviews: list[dict[str, Any]] = Field(default_factory=list, max_length=1000)


@router.get("/crawl-stats")
def get_crawl_stats(
    client: ChClientDependency,
    auth: ViewerAuth,
    marketplace: str = Query(default="all", pattern=r"^(all|wb|ozon|ym)$"),
    days: int = Query(default=7, ge=1, le=90),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, object]:
    """Return aggregated crawl/parsing stats and recent runs across WB, Ozon, YM."""
    _ = auth  # verified authenticated viewer
    where = "started_at >= now() - INTERVAL {days:UInt16} DAY"
    params: dict[str, Any] = {"days": days, "limit": limit}
    if marketplace != "all":
        where += " AND marketplace = {marketplace:String}"
        params["marketplace"] = marketplace

    summary_rows = client.query(
        "SELECT marketplace, source_tier, status, count() AS runs,"
        " sum(requested_count) AS requested, sum(succeeded_count) AS succeeded,"
        " sum(failed_count) AS failed, avg(duration_ms) AS avg_duration_ms,"
        " max(finished_at) AS last_run_at"
        f" FROM raw_competitor_crawl_runs FINAL WHERE {where}"
        " GROUP BY marketplace, source_tier, status"
        " ORDER BY marketplace, source_tier, status",
        parameters=params,
    )
    summary = [
        {
            "marketplace": str(r[0]),
            "source_tier": str(r[1]),
            "status": str(r[2]),
            "runs": int(r[3]),
            "requested_count": int(r[4]),
            "succeeded_count": int(r[5]),
            "failed_count": int(r[6]),
            "avg_duration_ms": round(float(r[7] or 0.0), 1),
            "last_run_at": str(r[8]),
        }
        for r in summary_rows.result_rows
    ]

    recent_rows = client.query(
        "SELECT run_id, marketplace, task_name, source_tier, started_at, finished_at,"
        " duration_ms, requested_count, succeeded_count, failed_count, status,"
        " error_counts_json, warnings_json"
        f" FROM raw_competitor_crawl_runs FINAL WHERE {where}"
        " ORDER BY started_at DESC LIMIT {limit:UInt16}",
        parameters=params,
    )
    recent_runs = [
        {
            "run_id": str(r[0]),
            "marketplace": str(r[1]),
            "task_name": str(r[2]),
            "source_tier": str(r[3]),
            "started_at": str(r[4]),
            "finished_at": str(r[5]),
            "duration_ms": int(r[6]),
            "requested_count": int(r[7]),
            "succeeded_count": int(r[8]),
            "failed_count": int(r[9]),
            "status": str(r[10]),
            "error_counts": json.loads(r[11]) if r[11] else {},
            "warnings": json.loads(r[12]) if r[12] else [],
        }
        for r in recent_rows.result_rows
    ]

    return {
        "marketplace": marketplace,
        "days": days,
        "settings": get_competitor_observability_settings(),
        "summary": summary,
        "recent_runs": recent_runs,
    }


@router.get("/crawl-logs")
def get_crawl_logs(
    client: ChClientDependency,
    auth: ViewerAuth,
    marketplace: str = Query(default="all", pattern=r"^(all|wb|ozon|ym)$"),
    run_id: str | None = Query(default=None, max_length=128),
    outcome: str | None = Query(default=None, max_length=64),
    target_id: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=10000),
) -> dict[str, object]:
    """Return detailed per-request crawl logs (written when enabled in settings)."""
    _ = auth
    clauses = ["1 = 1"]
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if marketplace != "all":
        clauses.append("marketplace = {marketplace:String}")
        params["marketplace"] = marketplace
    if run_id:
        clauses.append("run_id = {run_id:String}")
        params["run_id"] = run_id
    if outcome:
        clauses.append("outcome = {outcome:String}")
        params["outcome"] = outcome
    if target_id:
        clauses.append("target_id = {target_id:String}")
        params["target_id"] = target_id

    where_sql = " AND ".join(clauses)
    rows = client.query(
        "SELECT ts, run_id, marketplace, source_tier, target_type, target_id,"
        " http_status, outcome, latency_ms, items_extracted, message"
        f" FROM raw_competitor_crawl_logs WHERE {where_sql}"
        " ORDER BY ts DESC LIMIT {limit:UInt16} OFFSET {offset:UInt32}",
        parameters=params,
    )

    items = [
        {
            "ts": str(r[0]),
            "run_id": str(r[1]),
            "marketplace": str(r[2]),
            "source_tier": str(r[3]),
            "target_type": str(r[4]),
            "target_id": str(r[5]),
            "http_status": int(r[6]),
            "outcome": str(r[7]),
            "latency_ms": int(r[8]),
            "items_extracted": int(r[9]),
            "message": str(r[10]),
        }
        for r in rows.result_rows
    ]

    return {
        "marketplace": marketplace,
        "settings": get_competitor_observability_settings(),
        "limit": limit,
        "offset": offset,
        "items": items,
    }


@router.post("/review-signals")
def compute_review_signals(
    body: ReviewSignalsRequest,
    auth: ViewerAuth,
) -> dict[str, object]:
    """Compute deterministic review authenticity & defect signals (zero-PII)."""
    _ = auth
    report = analyze_review_signals(body.reviews)
    return report.to_dict()
