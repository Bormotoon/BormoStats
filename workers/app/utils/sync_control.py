"""Shared sync settings, account registration, and HTTP 420/429 rate-limit helpers."""

from __future__ import annotations

import contextlib
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from app.celery_app import celery_app
from app.utils.runtime import log_task_run
from app.utils.watermarks import set_watermark


def parse_optional_date(raw: str | date | None) -> date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(str(raw)[:10])


def get_dataset_sync_settings(
    ch: Any,
    marketplace: str,
    dataset: str,
    organization_id: str = "default",
    *,
    default_history_days: int = 30,
    default_overlap_days: int = 2,
) -> dict[str, Any]:
    """Read dataset sync settings from sys_sync_settings with safe defaults."""
    defaults = {
        "enabled": True,
        "history_days": default_history_days,
        "overlap_days": default_overlap_days,
    }
    if not dataset or ch is None or not hasattr(ch, "query"):
        return defaults
    try:
        rows = ch.query(
            "SELECT enabled, history_days, overlap_days FROM sys_sync_settings FINAL"
            " WHERE organization_id = {oid:String} AND marketplace = {mp:String}"
            " AND dataset = {ds:String} LIMIT 1",
            parameters={"oid": organization_id, "mp": marketplace, "ds": dataset},
        ).result_rows
        if not rows:
            return defaults
        enabled_val, hist_val, overlap_val = rows[0]
        return {
            "enabled": bool(int(enabled_val)),
            "history_days": max(1, min(int(hist_val or default_history_days), 365)),
            "overlap_days": max(
                0,
                min(int(overlap_val if overlap_val is not None else default_overlap_days), 30),
            ),
        }
    except Exception:
        return defaults


def ensure_marketplace_account_registered(
    ch: Any,
    marketplace: str,
    account_id: str,
    organization_id: str = "default",
    title: str = "",
) -> None:
    """Register active marketplace account in dim_account if missing."""
    aid = (account_id or "").strip()
    if ch is None or not aid or aid == "default":
        return
    with contextlib.suppress(Exception):
        existing = ch.query(
            "SELECT count() FROM dim_account FINAL"
            " WHERE marketplace = {mp:String} AND account_id = {aid:String}",
            parameters={"mp": marketplace, "aid": aid},
        ).result_rows
        if existing and int(existing[0][0] or 0) > 0:
            return
        resolved_title = title.strip() or f"{marketplace.upper()} ({aid})"
        now = datetime.now(UTC).replace(tzinfo=None)
        ch.command(
            "INSERT INTO dim_account (account_id, marketplace, organization_id, title, created_at)"
            " VALUES ({aid:String}, {mp:String}, {oid:String}, {title:String}, {ts:DateTime})",
            parameters={
                "aid": aid,
                "mp": marketplace,
                "oid": organization_id,
                "title": resolved_title,
                "ts": now,
            },
        )


def extract_retry_after_seconds(exc: Exception, *, min_seconds: int = 60) -> int:
    """Extract Retry-After / X-Ratelimit-Retry seconds from HTTP 420/429 exceptions."""
    raw_val: int | None = None
    if hasattr(exc, "retry_after_seconds"):
        with contextlib.suppress(Exception):
            raw_val = int(exc.retry_after_seconds)
    if raw_val is None and isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        headers = exc.response.headers
        for hdr in ("Retry-After", "retry-after", "X-Ratelimit-Retry", "x-ratelimit-retry"):
            val = headers.get(hdr)
            if val:
                with contextlib.suppress(ValueError):
                    raw_val = int(float(val))
                    break
    return max(min_seconds, raw_val or min_seconds)


def schedule_rate_limit_retry(
    redis_client: Any,
    *,
    marketplace: str,
    source: str,
    account_id: str,
    task_name: str,
    retry_after_seconds: int,
    kwargs: dict[str, Any] | None = None,
) -> bool:
    """Schedule a single delayed retry using a Redis dedup lock."""
    key = f"ratelimit:{marketplace}:{source}:{account_id}"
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


def handle_collector_rate_limit(
    ch: Any,
    redis_client: Any,
    *,
    marketplace: str,
    exc: Exception,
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
    min_retry_seconds: int = 60,
) -> dict[str, Any]:
    """Record partial/rate_limited state and schedule a single resume task."""
    status = "partial" if completed_to is not None else "rate_limited"
    if watermark and completed_to is not None:
        wm_ts = datetime.combine(completed_to, datetime.max.time(), tzinfo=UTC)
        set_watermark(ch, source, account_id, wm_ts)

    retry_after = extract_retry_after_seconds(exc, min_seconds=min_retry_seconds)
    effective_kwargs = dict(retry_kwargs or {})
    if completed_to is not None and requested_to is not None and completed_to < requested_to:
        next_from = (completed_to + timedelta(days=1)).isoformat()
        effective_kwargs.setdefault("date_from", next_from)
        effective_kwargs.setdefault("date_to", requested_to.isoformat())
        with contextlib.suppress(Exception):
            redis_client.set(
                f"{marketplace}:backfill:progress:{source}:{account_id}",
                completed_to.isoformat(),
                ex=3600,
            )
    elif requested_from is not None and requested_to is not None:
        effective_kwargs.setdefault("date_from", requested_from.isoformat())
        effective_kwargs.setdefault("date_to", requested_to.isoformat())

    if backfill_days is not None:
        effective_kwargs.setdefault("days", backfill_days)

    schedule_rate_limit_retry(
        redis_client,
        marketplace=marketplace,
        source=source,
        account_id=account_id,
        task_name=task_name,
        retry_after_seconds=retry_after,
        kwargs=effective_kwargs,
    )

    status_code = (
        exc.response.status_code
        if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None
        else 420
    )
    reason = f"rate_limited_{status_code}"
    next_retry_at = (datetime.now(UTC) + timedelta(seconds=retry_after)).isoformat()
    endpoint = str(
        exc.request.url
        if isinstance(exc, httpx.HTTPStatusError) and exc.request is not None
        else getattr(exc, "endpoint", source)
    )
    meta = {
        "reason": reason,
        "endpoint": endpoint,
        "retry_after_seconds": retry_after,
        "next_retry_at": next_retry_at,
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
        f"{reason} on {endpoint}",
        meta=meta,
    )
    return {
        "status": status,
        "reason": reason,
        "rows": total_inserted,
        "run_id": run_id,
        "retry_after_seconds": retry_after,
        "completed_to": meta["completed_to"],
    }


def trigger_post_backfill_rebuild(
    days: int,
    redis_client: Any = None,
    *,
    start_day: date | None = None,
) -> None:
    """Enqueue transform (with chained mart rebuild) after a backfill, deduplicated for 30s."""
    resolved_days = int(days)
    if start_day is not None:
        moscow_today = datetime.now(ZoneInfo("Europe/Moscow")).date()
        resolved_days = max(resolved_days, (moscow_today - start_day).days + 1)
    safe_days = max(1, min(resolved_days, 730))
    if redis_client is not None:
        acquired = True
        with contextlib.suppress(Exception):
            acquired = bool(
                redis_client.set(f"sync:post_backfill_rebuild:{safe_days}", "1", nx=True, ex=30)
            )
        if not acquired:
            return
    with contextlib.suppress(Exception):
        celery_app.send_task(
            "tasks.transforms.transform_backfill_days",
            kwargs={"days": safe_days, "chain_marts": True},
        )
