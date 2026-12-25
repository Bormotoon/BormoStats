"""Atomic report quota coordination and persistent window checkpointing.

Coordinates rate-limited asynchronous report generation (such as Yandex Market
``POST /v2/reports/shows-sales/generate``) across Celery workers, beat schedules,
and manual triggers without blocking workers or leaking API tokens into keys/logs.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

YM_SHOWS_SALES_DEFAULT_INTERVAL_SECONDS = 600
YM_SHOWS_SALES_MEDIUM_INTERVAL_SECONDS = 360
YM_SHOWS_SALES_DEFAULT_MAX_RETRIES = 6
CHECKPOINT_TTL_SECONDS = 7 * 24 * 3600

_IN_PROCESS_QUOTA_LOCK = threading.Lock()

_LUA_TRY_RESERVE = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local interval = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])
local cur = tonumber(redis.call('GET', key) or '0')
if cur > now then
    return {0, tostring(cur)}
end
local next_allowed = now + interval
redis.call('SET', key, tostring(next_allowed), 'EX', ttl)
return {1, tostring(next_allowed)}
"""

_LUA_EXTEND_COOLDOWN = """
local key = KEYS[1]
local target = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local cur = tonumber(redis.call('GET', key) or '0')
local effective = target
if cur > effective then
    effective = cur
end
redis.call('SET', key, tostring(effective), 'EX', ttl)
return tostring(effective)
"""


def _medium(tariff_tier: str | None) -> bool:
    """Use faster limits only when the Medium tier is explicitly confirmed."""
    raw = (
        tariff_tier
        if tariff_tier is not None
        else (os.getenv("YM_TARIFF_TIER") or os.getenv("YM_SUBSCRIPTION_TIER") or "")
    )
    normalized = str(raw).strip().lower()
    return normalized in {"medium", "медиум", "ym_medium"}


def resolve_ym_finance_interval_seconds() -> int:
    return 60 if _medium(None) else 120


def resolve_ym_shows_sales_interval_seconds(tariff_tier: str | None = None) -> int:
    if _medium(tariff_tier):
        return YM_SHOWS_SALES_MEDIUM_INTERVAL_SECONDS
    return YM_SHOWS_SALES_DEFAULT_INTERVAL_SECONDS


def split_inclusive_windows(
    start: date, end: date, *, max_days: int = 30
) -> list[tuple[date, date]]:
    """Split [start, end] into contiguous, non-overlapping inclusive windows of <= max_days."""
    if end < start:
        return []
    step = max(1, int(max_days)) - 1
    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        win_end = min(cursor + timedelta(days=step), end)
        windows.append((cursor, win_end))
        cursor = win_end + timedelta(days=1)
    return windows


def _quota_key(marketplace: str, report_type: str, scope_id: str) -> str:
    safe_scope = str(scope_id or "default").strip() or "default"
    return f"quota:{marketplace}:{report_type}:scope:{safe_scope}"


def _decode_str(val: Any) -> str:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val) if val is not None else ""


class ReportQuotaCoordinator:
    """Atomic Redis-backed quota coordinator with deterministic clock injection for tests."""

    def __init__(
        self,
        redis_client: Any,
        *,
        marketplace: str,
        report_type: str,
        scope_id: str,
        now_fn: Callable[[], datetime] | None = None,
        strict: bool = False,
    ) -> None:
        self.strict = strict
        self.redis = redis_client
        self.marketplace = marketplace
        self.report_type = report_type
        self.scope_id = str(scope_id or "default").strip() or "default"
        self.key = _quota_key(marketplace, report_type, self.scope_id)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

    def now_utc(self) -> datetime:
        dt = self._now_fn()
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

    def try_reserve(self, interval_seconds: int) -> tuple[bool, int, datetime]:
        """Atomically reserve the next slot.

        Returns ``(reserved, wait_seconds, next_allowed_utc)``.
        When ``reserved`` is True, ``wait_seconds == 0`` and the slot is claimed.
        When ``reserved`` is False, callers MUST NOT send POST and should retry at
        ``next_allowed_utc`` (after ``wait_seconds``).
        """
        interval = max(1, int(interval_seconds))
        ttl = max(interval * 3, 3600)
        now_dt = self.now_utc()
        now_epoch = now_dt.timestamp()

        if self.redis is not None and hasattr(self.redis, "eval"):
            try:
                res = self.redis.eval(_LUA_TRY_RESERVE, 1, self.key, now_epoch, interval, ttl)
                allowed = int(res[0]) == 1
                next_epoch = float(_decode_str(res[1]))
                wait = 0 if allowed else max(1, math.ceil(next_epoch - now_epoch))
                return allowed, wait, datetime.fromtimestamp(next_epoch, tz=UTC)
            except Exception:
                pass

        if self.strict:
            raise RuntimeError("YM report quota requires atomic Redis reservation")
        # Fallback for fake Redis or environments without Lua support
        with _IN_PROCESS_QUOTA_LOCK:
            cur_epoch = 0.0
            if self.redis is not None and hasattr(self.redis, "get"):
                try:
                    raw = self.redis.get(self.key)
                    if raw is not None:
                        cur_epoch = float(_decode_str(raw))
                except Exception:
                    cur_epoch = 0.0
            if cur_epoch > now_epoch:
                wait = max(1, math.ceil(cur_epoch - now_epoch))
                return False, wait, datetime.fromtimestamp(cur_epoch, tz=UTC)
            next_epoch = now_epoch + interval
            if self.redis is not None and hasattr(self.redis, "set"):
                with contextlib.suppress(Exception):
                    self.redis.set(self.key, str(next_epoch), ex=ttl)
            return True, 0, datetime.fromtimestamp(next_epoch, tz=UTC)

    def record_rate_limit(
        self,
        *,
        interval_seconds: int,
        retry_after_seconds: int | None = None,
    ) -> tuple[int, datetime]:
        """Extend quota cooldown after HTTP 420/429, honoring any later server deadline."""
        base_interval = max(1, int(interval_seconds))
        requested_wait = max(base_interval, int(retry_after_seconds or 0))
        now_dt = self.now_utc()
        now_epoch = now_dt.timestamp()
        target_epoch = now_epoch + requested_wait
        ttl = max(requested_wait * 3, 3600)

        effective_epoch = target_epoch
        if self.redis is not None and hasattr(self.redis, "eval"):
            try:
                raw = self.redis.eval(_LUA_EXTEND_COOLDOWN, 1, self.key, target_epoch, ttl)
                effective_epoch = float(_decode_str(raw))
            except Exception:
                effective_epoch = target_epoch
        else:
            with _IN_PROCESS_QUOTA_LOCK:
                cur_epoch = 0.0
                if self.redis is not None and hasattr(self.redis, "get"):
                    try:
                        raw = self.redis.get(self.key)
                        if raw is not None:
                            cur_epoch = float(_decode_str(raw))
                    except Exception:
                        cur_epoch = 0.0
                effective_epoch = max(cur_epoch, target_epoch)
                if self.redis is not None and hasattr(self.redis, "set"):
                    with contextlib.suppress(Exception):
                        self.redis.set(self.key, str(effective_epoch), ex=ttl)

        wait = max(1, math.ceil(effective_epoch - now_epoch))
        return wait, datetime.fromtimestamp(effective_epoch, tz=UTC)


class ShowsSalesCheckpointStore:
    """Persistent Redis-backed checkpoint for resumable shows-sales report collection."""

    def __init__(
        self,
        redis_client: Any,
        *,
        scope_id: str,
        account_id: str,
        mode: str,
    ) -> None:
        self.redis = redis_client
        self.scope_id = str(scope_id or "default").strip() or "default"
        self.account_id = str(account_id or "default").strip() or "default"
        self.mode = str(mode or "backfill").strip() or "backfill"

    def _job_key(self, job_id: str) -> str:
        return f"ym:shows_sales:job:{self.scope_id}:{self.account_id}:{job_id}"

    def _active_key(self) -> str:
        return f"ym:shows_sales:active:{self.scope_id}:{self.account_id}:{self.mode}"

    def load_job(self, job_id: str) -> dict[str, Any] | None:
        if self.redis is None or not job_id or not hasattr(self.redis, "get"):
            return None
        try:
            raw = self.redis.get(self._job_key(job_id))
            if not raw:
                return None
            parsed = json.loads(_decode_str(raw))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    def load_active(self) -> dict[str, Any] | None:
        if self.redis is None or not hasattr(self.redis, "get"):
            return None
        try:
            raw_id = self.redis.get(self._active_key())
            if not raw_id:
                return None
            return self.load_job(_decode_str(raw_id))
        except Exception:
            return None

    def save(self, job: dict[str, Any], *, set_active: bool = True) -> None:
        if self.redis is None or not hasattr(self.redis, "set"):
            return
        job_id = str(job.get("job_id") or "")
        if not job_id:
            return
        payload = json.dumps(job, ensure_ascii=True, sort_keys=True)
        try:
            self.redis.set(self._job_key(job_id), payload, ex=CHECKPOINT_TTL_SECONDS)
            if set_active:
                self.redis.set(self._active_key(), job_id, ex=CHECKPOINT_TTL_SECONDS)
        except Exception:
            pass

    def clear_active(self, job_id: str | None = None) -> None:
        if self.redis is None or not hasattr(self.redis, "delete"):
            return
        try:
            if job_id:
                cur = self.redis.get(self._active_key()) if hasattr(self.redis, "get") else None
                if cur is None or _decode_str(cur) == job_id:
                    self.redis.delete(self._active_key())
            else:
                self.redis.delete(self._active_key())
        except Exception:
            pass

    @staticmethod
    def create_job(
        *,
        account_id: str,
        campaign_id: str,
        business_id: str,
        task_name: str,
        mode: str,
        requested_from: date,
        requested_to: date,
        max_retry_attempts: int = YM_SHOWS_SALES_DEFAULT_MAX_RETRIES,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        windows = [
            [w_start.isoformat(), w_end.isoformat()]
            for w_start, w_end in split_inclusive_windows(requested_from, requested_to, max_days=30)
        ]
        ts = (now_utc or datetime.now(UTC)).isoformat()
        return {
            "job_id": uuid.uuid4().hex[:16],
            "account_id": account_id,
            "campaign_id": campaign_id,
            "business_id": business_id,
            "task_name": task_name,
            "mode": mode,
            "requested_from": requested_from.isoformat(),
            "requested_to": requested_to.isoformat(),
            "windows": windows,
            "completed_windows": [],
            "empty_windows": [],
            "pending_report_id": None,
            "pending_report_window": None,
            "retry_attempts": 0,
            "max_retry_attempts": max(1, int(max_retry_attempts)),
            "total_inserted": 0,
            "next_retry_at": None,
            "last_reason": "",
            "status": "running",
            "created_at": ts,
            "updated_at": ts,
        }


def remaining_windows_for_job(job: dict[str, Any]) -> list[list[str]]:
    completed = {tuple(w) for w in (job.get("completed_windows") or []) if len(w) == 2}
    return [w for w in (job.get("windows") or []) if len(w) == 2 and tuple(w) not in completed]


def completed_bounds_for_job(job: dict[str, Any]) -> tuple[str | None, str | None]:
    completed = [w for w in (job.get("completed_windows") or []) if len(w) == 2]
    if not completed:
        return None, None
    return min(w[0] for w in completed), max(w[1] for w in completed)
