"""Resolve finance coverage and quota diagnostics per account across all marketplaces."""

from collections.abc import Iterable
from datetime import date, datetime
from typing import Any

_RATE_LIMIT_REASONS = frozenset(
    {
        "quota_wait",
        "quota_unavailable",
        "rate_limited_420",
        "rate_limited_429",
        "rate_limit_budget_exhausted",
    }
)


def _iso_day(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if value is None:
        return None
    raw = str(value).strip()[:10]
    if len(raw) != 10:
        return None
    try:
        date.fromisoformat(raw)
    except ValueError:
        return None
    return raw


def _requested_window(meta: dict[str, Any]) -> tuple[str | None, str | None]:
    start = _iso_day(meta.get("requested_from") or meta.get("from_day"))
    end = _iso_day(meta.get("requested_to") or meta.get("to_day"))
    return start, end


def covered_days(days: set[str], runs: Iterable[dict[str, Any]]) -> set[str]:
    """Return dates covered by a successful report, newest evidence first.

    A newer non-success run covering an unresolved date (via ``remaining_*`` or
    ``requested_*``) prevents an older ``success`` run from retroactively marking
    that date covered.
    """
    unresolved = set(days)
    covered: set[str] = set()
    for run in runs:
        if not unresolved:
            break
        meta = run.get("meta") or {}
        status = str(run.get("status") or "").lower()
        req_start, req_end = _requested_window(meta)
        if status == "success":
            if req_start and req_end:
                matching = {day for day in unresolved if req_start <= day <= req_end}
                covered.update(matching)
                unresolved.difference_update(matching)
            continue

        comp_start = _iso_day(meta.get("completed_from"))
        comp_end = _iso_day(meta.get("completed_to"))
        if comp_start and comp_end:
            matching = {day for day in unresolved if comp_start <= day <= comp_end}
            covered.update(matching)
            unresolved.difference_update(matching)

        if status in {"rate_limited", "partial", "failed"}:
            rem_start = _iso_day(meta.get("remaining_from")) or req_start
            rem_end = _iso_day(meta.get("remaining_to")) or req_end
            if rem_start and rem_end:
                blocked = {day for day in unresolved if rem_start <= day <= rem_end}
                unresolved.difference_update(blocked)
    return covered


def has_pending_quota(missing_days: set[str], runs: Iterable[dict[str, Any]]) -> bool:
    """Runs must be scoped to one account and ordered by completion descending."""
    unresolved = set(missing_days)
    for run in runs:
        if not unresolved:
            break
        meta = run.get("meta") or {}
        status = str(run.get("status") or "").lower()
        start, end = _requested_window(meta)
        if status == "success" and start and end:
            unresolved = {day for day in unresolved if not start <= day <= end}
            continue
        # A partial run can still confirm a completed prefix.
        completed_from = _iso_day(meta.get("completed_from"))
        completed_to = _iso_day(meta.get("completed_to"))
        if completed_from and completed_to:
            unresolved = {day for day in unresolved if not completed_from <= day <= completed_to}
        reason = str(meta.get("reason") or run.get("message") or "").lower()
        if status not in {"rate_limited", "partial"} or reason not in _RATE_LIMIT_REASONS:
            continue
        remaining_from = _iso_day(meta.get("remaining_from")) or start
        remaining_to = _iso_day(meta.get("remaining_to")) or end
        if (
            remaining_from
            and remaining_to
            and any(remaining_from <= day <= remaining_to for day in unresolved)
        ):
            return True
    return False
