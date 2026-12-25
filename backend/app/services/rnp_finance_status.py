"""Resolve quota diagnostics only for uncovered dates of the selected account."""

from collections.abc import Iterable
from typing import Any


def covered_days(days: set[str], runs: Iterable[dict[str, Any]]) -> set[str]:
    """Return dates covered by a successful report, newest evidence first."""
    unresolved = set(days)
    covered: set[str] = set()
    for run in runs:
        meta = run.get("meta") or {}
        status = str(run.get("status") or "").lower()
        start, end = meta.get("requested_from"), meta.get("requested_to")
        if status != "success":
            start, end = meta.get("completed_from"), meta.get("completed_to")
        if not start or not end:
            continue
        matching = {day for day in unresolved if str(start)[:10] <= day <= str(end)[:10]}
        covered.update(matching)
        unresolved.difference_update(matching)
    return covered


def has_pending_quota(missing_days: set[str], runs: Iterable[dict[str, Any]]) -> bool:
    """Runs must be scoped to one account and ordered by completion descending."""
    unresolved = set(missing_days)
    for run in runs:
        if not unresolved:
            break
        meta = run.get("meta") or {}
        status = str(run.get("status") or "").lower()
        start = meta.get("requested_from")
        end = meta.get("requested_to")
        if status == "success" and start and end:
            unresolved = {day for day in unresolved if not str(start)[:10] <= day <= str(end)[:10]}
            continue
        # A partial run can still confirm a completed prefix.
        completed_from, completed_to = meta.get("completed_from"), meta.get("completed_to")
        if completed_from and completed_to:
            unresolved = {
                day
                for day in unresolved
                if not str(completed_from)[:10] <= day <= str(completed_to)[:10]
            }
        reason = str(meta.get("reason") or run.get("message") or "").lower()
        if status not in {"rate_limited", "partial"} or reason not in {
            "quota_wait",
            "rate_limited_420",
            "rate_limit_budget_exhausted",
        }:
            continue
        remaining_from = meta.get("remaining_from") or start
        remaining_to = meta.get("remaining_to") or end
        if (
            remaining_from
            and remaining_to
            and any(str(remaining_from)[:10] <= day <= str(remaining_to)[:10] for day in unresolved)
        ):
            return True
    return False
