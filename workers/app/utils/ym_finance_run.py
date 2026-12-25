"""Track YM finance work inside the current marketplace credentials snapshot."""

from __future__ import annotations

import calendar
import inspect
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from functools import wraps
from typing import Any
from uuid import uuid4

from common import ym_finance_run as runs
from common import ym_quota

current_parent: ContextVar[str | None] = ContextVar("ym_parent", default=None)


def _period(name: str, params: dict[str, Any]) -> tuple[str, date, date]:
    from app.tasks import ym_collect as collector

    from common.dates_msk import moscow_today

    today = datetime.now(UTC).date()
    start = collector._parse_optional_date(params.get("date_from"))
    end = collector._parse_optional_date(params.get("date_to"))
    if name == "ym_netting_bonuses_month":
        year = params["year"] or (start or today).year
        month = params["month"] or (start or today).month
        return (
            f"bonuses:{year:04}-{month:02}",
            date(year, month, 1),
            date(year, month, calendar.monthrange(year, month)[1]),
        )
    days = max(1, min(params.get("days", 3), 365))
    if name == "ym_marketplace_services_collect":
        end = end or today
        return "services", start or end - timedelta(days=days), end
    end = end or moscow_today()
    return "main", start or end - timedelta(days=days), end


def tracked[**P](fn: Callable[P, dict[str, Any]]) -> Callable[P, dict[str, Any]]:
    signature = inspect.signature(fn)
    name = fn.__name__

    @wraps(fn)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> dict[str, Any]:
        from app.tasks import ym_collect as collector
        from app.utils import marketplace_credentials as credentials
        from app.utils.runtime import get_ch_client, log_task_run, new_run_context

        business = collector._business_id()
        if not ym_quota.enabled(business):
            return fn(*args, **kwargs)
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        params = bound.arguments
        account = params["account_id"]
        parent = params["parent_id"] or str(uuid4())
        params["parent_id"] = parent
        part, start, end = _period(name, params)
        if part == "services":
            params.update(date_from=start.isoformat(), date_to=end.isoformat())
        scope = {
            "organization_id": credentials.organization_id("ym"),
            "business_id": str(business),
            "account_id": account,
            "targets": sorted(collector._targets(account)),
        }
        nested = current_parent.get() is not None
        cached = runs.claim(
            parent,
            part,
            scope,
            start.isoformat(),
            end.isoformat(),
            resume=not nested and bool(ym_quota.resume_id.get()),
        )
        if cached is not None:
            if part == "services" and not current_parent.get():
                run_id, started = new_run_context()
                runs.alias(parent, run_id)
                log_task_run(
                    get_ch_client(),
                    "tasks.ym_collect." + name,
                    run_id,
                    started,
                    "partial" if cached["status"] == "pending" else cached["status"],
                    0,
                    "ym_services_joined",
                    meta={
                        "account_id": account or collector._primary_account_id(),
                        "parent_id": parent,
                    },
                )
                cached["run_id"] = run_id
            if part == "main":
                cached.update(runs.finance_run(parent) or {})
            return {**cached, "parent_id": parent}
        token = current_parent.set(parent)
        resume_token = ym_quota.resume_id.set(None) if nested else None
        try:
            result = fn(*bound.args, **bound.kwargs)
            if result.get("reason") == "lock_not_acquired":
                from app.utils.ym_dispatch import defer_busy

                result = defer_busy("tasks.ym_collect." + name, dict(params))
        except Exception as exc:
            runs.finish(parent, part, {"status": "failed", "reason": type(exc).__name__})
            raise
        finally:
            if resume_token is not None:
                ym_quota.resume_id.reset(resume_token)
            current_parent.reset(token)
        runs.finish(parent, part, result)
        if part == "main":
            summary = runs.finance_run(parent)
            if summary is None:
                raise RuntimeError("ym_finance_run_missing")
            result.update(summary)
            result["retry_scheduled"] = bool(summary["next_retry_at"])
        result["parent_id"] = parent
        return result

    return wrapped
