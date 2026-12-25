"""Durable delayed YM tasks. Broker messages carry only the continuation identifier."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import time
from contextvars import ContextVar
from datetime import date
from typing import Any

from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.report_quota import ReportQuotaCoordinator

from collectors.ym.errors import YmRateLimitError
from common.ym_quota import NET, SERVICES, enabled, interval, iso, resume_id, transaction

_download: ContextVar[str | None] = ContextVar("ym_download", default=None)


def commit_download() -> None:
    ticket = _download.get()
    if ticket:
        finish(ticket)
        _download.set(None)


def _owner() -> str:
    return credentials.organization_id("ym") or "default"


class DeferredError(YmRateLimitError):
    def __init__(self, kind: str, ticket: str, reason: str, wait: int, attempts: int = 0) -> None:
        self.bounds: tuple[date | None, date | None] = (None, None)
        super().__init__(reason, endpoint=f"/v2/reports/{kind}/generate", retry_after_seconds=wait)
        self.ticket = ticket
        self.reason = reason
        self.attempts = attempts


def reserve(
    redis: Any, kind: str, scope: str, ticket: str
) -> tuple[ReportQuotaCoordinator, str | DeferredError | None]:
    quota = ReportQuotaCoordinator(
        redis, marketplace="ym", report_type=kind, scope_id=scope, strict=True
    )
    gap = interval(kind)
    with transaction() as db:
        now = time.time()
        db.execute("DELETE FROM tickets WHERE expires<=?", (now,))
        db.execute(
            "INSERT OR IGNORE INTO tickets(id,scope,created,queued,expires) VALUES(?,?,?,1,?)",
            (ticket, quota.key, now, now + 180),
        )
        row = db.execute("SELECT * FROM tickets WHERE id=?", (ticket,)).fetchone()
        if row["report"]:
            return quota, row["report"]
        head = db.execute(
            "SELECT id FROM tickets WHERE scope=? AND queued=1 ORDER BY created,rowid LIMIT 1",
            (quota.key,),
        ).fetchone()
        saved = db.execute("SELECT until FROM limits WHERE scope=?", (quota.key,)).fetchone()
        until = saved[0] if saved else 0
        if until > now or (head and head[0] != ticket):
            wait = max(5, math.ceil(until - now)) if until > now else max(15, min(gap, 30))
            return quota, DeferredError(kind, ticket, "quota_wait", wait, row["attempts"])
        try:
            ok, wait, end = quota.try_reserve(gap)
        except Exception:
            db.execute("UPDATE tickets SET attempts=attempts+1 WHERE id=?", (ticket,))
            return quota, DeferredError(kind, ticket, "quota_unavailable", 60, row["attempts"] + 1)
        db.execute("INSERT OR REPLACE INTO limits VALUES(?,?,0)", (quota.key, end.timestamp()))
        if not ok:
            return quota, DeferredError(kind, ticket, "quota_wait", wait, row["attempts"])
        db.execute("UPDATE tickets SET queued=0 WHERE id=?", (ticket,))
        return quota, None


def finish(ticket: str) -> None:
    with transaction() as db:
        db.execute("DELETE FROM tickets WHERE id=?", (ticket,))


def fetch_report(
    client: Any,
    redis: Any,
    kind: str,
    body: dict[str, Any],
    account: list[str],
    *,
    sheet_name: str | None = None,
) -> Any:
    from app.utils.ym_finance_run import current_parent

    _download.set(None)
    multi = kind == SERVICES
    business = str(body.get("businessId") or "")
    if kind not in (NET, SERVICES) or not enabled(business):
        from app.tasks.ym_collect import _finance_slot

        with _finance_slot(redis, kind, business):
            if multi:
                return client.generate_and_fetch_multisheet_report(kind, body)
            if sheet_name:
                return client.generate_and_fetch_report(kind, body, sheet_name=sheet_name)
            return client.generate_and_fetch_report(kind, body)
    if not business.isdigit() or int(business) <= 0:
        raise ValueError("Не определён бизнес Яндекс Маркета")
    scope = f"{_owner()}:{business}"
    ticket = hashlib.sha256(
        json.dumps(
            [scope, kind, account, body, sheet_name, current_parent.get()],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    quota, report = reserve(redis, kind, scope, ticket)
    if isinstance(report, DeferredError):
        raise report
    if not report:
        try:
            report = client.start_report(kind, body, output_format="FILE" if multi else "CSV")
        except YmRateLimitError as exc:
            gap = interval(kind)
            wait = max(gap, exc.retry_after_seconds)
            with transaction() as db:
                with contextlib.suppress(Exception):
                    wait, _ = quota.record_rate_limit(
                        interval_seconds=gap, retry_after_seconds=wait
                    )
                end = time.time() + wait
                db.execute(
                    "UPDATE limits SET until=max(until,?),blocked=? WHERE scope=?",
                    (end, end, quota.key),
                )
                db.execute("UPDATE tickets SET attempts=attempts+1,queued=1 WHERE id=?", (ticket,))
                attempts = db.execute(
                    "SELECT attempts FROM tickets WHERE id=?", (ticket,)
                ).fetchone()[0]
            raise DeferredError(kind, ticket, "rate_limited_420", wait, attempts) from exc
        except Exception:
            finish(ticket)
            raise
        with transaction() as db:
            db.execute(
                "UPDATE tickets SET report=?,expires=? WHERE id=?",
                (report, time.time() + 86400, ticket),
            )
    try:
        if multi:
            data = client.poll_multisheet_report(report)
        else:
            data = client.poll_and_fetch_report(report, report_type=kind, sheet_name=sheet_name)
    except (TimeoutError, YmRateLimitError) as exc:
        with transaction() as db:
            db.execute("UPDATE tickets SET attempts=attempts+1 WHERE id=?", (ticket,))
            row_att = db.execute("SELECT attempts FROM tickets WHERE id=?", (ticket,)).fetchone()
            attempts = int(row_att[0]) if row_att else 1
        raise DeferredError(
            kind, ticket, "report_pending", getattr(exc, "retry_after_seconds", 60), attempts
        ) from exc
    except RuntimeError, ValueError:
        finish(ticket)
        raise
    _download.set(ticket)
    return data


def _publish(job: str, due: float) -> bool:
    from app.celery_app import celery_app

    try:
        celery_app.send_task(
            "tasks.ym_collect.ym_resume", args=[job], countdown=max(1, math.ceil(due - time.time()))
        )
        return True
    except Exception:
        return False


def defer(
    task: str,
    kwargs: dict[str, Any],
    wait: int,
    ticket: str | None = None,
    *,
    exhausted: bool = False,
) -> bool:
    business = credentials.value("YM_BUSINESS_ID", "")
    args = json.dumps(kwargs, sort_keys=True, default=str)
    job = hashlib.sha256(json.dumps([business, _owner(), task, args]).encode()).hexdigest()
    due = time.time() + wait
    with transaction() as db:
        if exhausted:
            db.execute("DELETE FROM tickets WHERE id=?", (ticket,))
            db.execute(
                "INSERT OR REPLACE INTO outbox(id,task,args,due,lease,business,org,failures)"
                " VALUES(?,?,?,?,?,?,?,7)",
                (job, task, args, due, due, business, _owner()),
            )
            return False
        if ticket:
            db.execute("UPDATE tickets SET expires=max(expires,?) WHERE id=?", (due + 300, ticket))
        if (
            job != resume_id.get()
            and db.execute("SELECT id FROM outbox WHERE id=?", (job,)).fetchone()
        ):
            return True
        db.execute(
            "INSERT OR REPLACE INTO outbox(id,task,args,due,lease,business,org,ticket)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (job, task, args, due, due + 45, business, _owner(), ticket),
        )
    return _publish(job, due)


def retry_stopped(job: str, business: str, org: str) -> bool:
    """Rearm only a stopped continuation. Normal quota checks still apply."""
    if not enabled(business):
        raise ValueError("Кабинет отключён")
    now = time.time()
    with transaction() as db:
        row = db.execute(
            "SELECT task,args FROM outbox WHERE id=? AND business=? AND org=? AND failures>=7",
            (job, business, org),
        ).fetchone()
        if not row:
            raise ValueError("Нет остановленного задания для этого кабинета")
        args = json.loads(row["args"])
        part = "main"
        if row["task"].endswith("ym_marketplace_services_collect"):
            part = "services"
        elif row["task"].endswith("ym_netting_bonuses_month"):
            part = f"bonuses:{args['year']:04}-{args['month']:02}"
        if not db.execute(
            "UPDATE ym_finance_parts SET active=1,touched=? WHERE owner=? AND part=?"
            " AND json_extract(result,'$.status') NOT IN ('success','completed')",
            (now, args["parent_id"], part),
        ).rowcount:
            raise ValueError("Часть уже завершена или не найдена")
        db.execute("UPDATE outbox SET due=?,lease=?,failures=0 WHERE id=?", (now, now + 45, job))
    return _publish(job, now)


def defer_busy(task_name: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    sent = defer(task_name, kwargs, 30)
    return dict(
        status="rate_limited",
        reason="lock_not_acquired",
        retry_scheduled=sent,
        retry_pending=not sent,
        next_retry_at=iso(time.time() + 30) if sent else None,
    )


@shared_task(name="tasks.ym_collect.ym_recover")
def recover() -> None:
    from common.ym_quota import db_path

    if not db_path().exists():
        return
    now = time.time()
    cutoff = now - 30 * 86400
    with transaction() as db:
        db.execute("DELETE FROM tickets WHERE expires<=?", (now,))
        db.execute("DELETE FROM outbox WHERE failures>=7 AND due<?", (cutoff,))
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ym_finance_parts'"
        ).fetchone():
            db.execute("DELETE FROM ym_finance_parts WHERE active=0 AND touched<?", (cutoff,))
            db.execute(
                "DELETE FROM ym_finance_alias WHERE parent NOT IN "
                "(SELECT DISTINCT parent FROM ym_finance_parts)"
            )
        rows = db.execute(
            "SELECT id, business FROM outbox WHERE lease<=? AND failures<7 LIMIT 40", (now,)
        ).fetchall()
        jobs = [row for row in rows if enabled(row["business"])]
        for row in jobs:
            db.execute("UPDATE outbox SET lease=? WHERE id=?", (now + 60, row["id"]))
    for row in jobs:
        if not _publish(row["id"], now):
            with transaction() as db:
                db.execute("UPDATE outbox SET failures=failures+1 WHERE id=?", (row["id"],))
                db.execute("""DELETE FROM tickets WHERE id IN
                    (SELECT ticket FROM outbox WHERE failures>=7)""")


@shared_task(name="tasks.ym_collect.ym_resume")
@credentials.marketplace_task("ym")
def resume(job: str) -> dict[str, Any] | None:
    from app.tasks import ym_collect

    now = time.time()
    republish_due: float | None = None
    with transaction() as db:
        row = db.execute("SELECT * FROM outbox WHERE id=?", (job,)).fetchone()
        if not row or row["failures"] >= 7:
            return None
        if not enabled(row["business"]):
            return None
        if row["business"] != credentials.value("YM_BUSINESS_ID", "") or row["org"] != _owner():
            db.execute("UPDATE outbox SET failures=7 WHERE id=?", (job,))
            if row["ticket"]:
                db.execute("DELETE FROM tickets WHERE id=?", (row["ticket"],))
            return None
        if row["due"] > now:
            db.execute("UPDATE outbox SET lease=? WHERE id=?", (row["due"] + 45, job))
            republish_due = float(row["due"])
        else:
            db.execute(
                "UPDATE outbox SET due=?,lease=?,failures=failures+1 WHERE id=?",
                (now + 1800, now + 1800, job),
            )
    if republish_due is not None:
        _publish(job, republish_due)
        return None
    token = resume_id.set(job)
    try:
        allowed = {
            "tasks.ym_collect.ym_finance_recent": ym_collect.ym_finance_recent,
            "tasks.ym_collect.ym_finance_backfill_days": ym_collect.ym_finance_backfill_days,
            "tasks.ym_collect.ym_marketplace_services_collect": (
                ym_collect.ym_marketplace_services_collect
            ),
            "tasks.ym_collect.ym_netting_bonuses_month": ym_collect.ym_netting_bonuses_month,
        }
        task: Any = allowed[row["task"]]
        result: dict[str, Any] = task(**json.loads(row["args"]))
        with transaction() as db:
            # A new deferral of this same part has replaced our lease.
            current = db.execute("SELECT due FROM outbox WHERE id=?", (job,)).fetchone()
            if not current or current[0] != now + 1800:
                return result
            if result.get("reason") == "lock_not_acquired" and not (
                result.get("retry_scheduled") or result.get("retry_pending")
            ):
                db.execute("UPDATE outbox SET due=?,lease=? WHERE id=?", (now + 30, now + 30, job))
            else:
                db.execute("DELETE FROM outbox WHERE id=?", (job,))
        return result
    finally:
        resume_id.reset(token)
