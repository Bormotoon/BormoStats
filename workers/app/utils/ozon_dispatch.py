"""Durable per-account dispatch for local Celery workers."""

from __future__ import annotations

import json
import time
from datetime import date
from typing import Any
from uuid import uuid4

from celery import current_task

from common import ozon_jobs as jobs
from common.dates_msk import moscow_today
from common.ozon_policy import mode, owner_key


def settings(ch: Any, org: str, ds: str) -> tuple[bool, int]:
    defaults = {"stocks": 60, "orders": 30, "ads": 180, "finance": 180, "cis_buyouts": 180}
    if ds not in defaults:
        return True, 3600
    rows = ch.query(
        "SELECT enabled,interval_minutes FROM sys_sync_settings FINAL WHERE marketplace='ozon' "
        "AND organization_id={org:String} AND dataset={ds:String} LIMIT 1",
        parameters={"org": org, "ds": ds},
    ).result_rows
    return (bool(rows[0][0]), max(1, int(rows[0][1])) * 60) if rows else (True, defaults[ds] * 60)


def dispatch(fn: Any, args: dict[str, Any], conn: Any, ch: Any) -> Any:
    ds = jobs.dataset_for(fn.__name__)
    if not ds or jobs.managed():
        return fn(**args)
    import os

    if not any(
        k.startswith("OZON_QUOTA_") and v in ("enforce", "pause") for k, v in os.environ.items()
    ):
        return fn(**args)
    owner = (
        conn.value("OZON_PERF_CLIENT_ID" if jobs.group_for(ds) == "ads" else "OZON_CLIENT_ID")
        if ds
        else None
    )
    if mode(jobs.group_for(ds), owner) in ("legacy", "shadow") and (
        getattr(getattr(current_task, "request", None), "headers", None) or {}
    ).get("ozon_resume"):
        return {"status": "skipped", "reason": "mode_changed"}
    if not ds or jobs.managed() or mode(jobs.group_for(ds), owner) in ("legacy", "shadow"):
        return fn(**args)
    org = conn.organization_id or "default"
    account = args["account_id"]
    scope = owner_key(owner)
    req = getattr(current_task, "request", None)
    headers = getattr(req, "headers", None) or {}
    task = "tasks." + ("history." if ds == "catalog" else "ozon_collect.") + fn.__name__
    priority = headers.get("ozon_priority") or ("history" if "backfill" in task else "scheduled")
    enabled, interval = settings(ch(), org, ds)
    if not enabled and priority != "manual":
        return {"status": "skipped", "reason": "disabled_in_sync_settings"}
    resume = headers.get("ozon_resume")
    if ds == "stocks" and priority == "scheduled" and not resume:
        with jobs.transaction() as db:
            recent = db.execute(
                "SELECT max(created) FROM jobs WHERE org=? AND account=? AND dataset=? AND scope=?",
                (org, account, ds, scope),
            ).fetchone()[0]
        if recent and time.time() - recent < interval:
            return {"status": "skipped", "reason": "schedule_interval"}
    if resume:
        with jobs.transaction() as db:
            row = db.execute(
                "SELECT org,account,scope,task,args FROM jobs WHERE id=?", (resume,)
            ).fetchone()
            if (
                not row
                or tuple(row[:4]) != (org, account, scope, task)
                or json.loads(row[4]) != args
            ):
                raise RuntimeError("ozon_resume_scope_mismatch")
        jid = resume
    else:
        jid = jobs.enqueue(
            org,
            account,
            scope,
            task,
            args,
            priority,
            getattr(req, "id", None) or uuid4().hex,
            interval,
        )
    job = jobs.claim(jid)
    if job and job["interval_s"] != interval:
        with jobs.transaction() as db:
            jobs.check_owner(db, job)
            db.execute("UPDATE jobs SET interval_s=? WHERE id=?", (interval, jid))
        job["interval_s"] = interval
    if not job:
        return {"status": "queued", "job_id": jid}
    return perform(job, lambda: fn(**args))


def perform(job: dict[str, Any], fn: Any) -> Any:
    try:
        with jobs.context(job):
            if mode(jobs.group_for(job["dataset"]), scope=job["scope"]) != "enforce":
                raise jobs.Defer(60, "paused")
            result = fn()
        if job.get("fallback") and result.get("status") == "success":
            with jobs.transaction() as db:
                jobs.check_owner(db, job)
                db.execute("DELETE FROM packets WHERE job=?", (job["id"],))
                db.execute("DELETE FROM attempts WHERE job=?", (job["id"],))
                db.execute("UPDATE jobs SET first=NULL,done=0 WHERE id=?", (job["id"],))
            raise jobs.Defer(job["interval_s"], "fallback", partial=True)
        if result.get("reason") == "lock_not_acquired":
            raise jobs.Defer(15, "busy")
        state = result.get("status", "failed")
        if state == "partial" and result.get("rows"):
            from app.utils.sync_control import trigger_post_backfill_rebuild

            trigger_post_backfill_rebuild(int(json.loads(job["args"]).get("days") or 14))
        if state == "success" and job["dataset"] not in ("catalog", "campaigns"):
            jobs.finish(job, "queued", "rebuild_pending", 0)
        else:
            jobs.finish(
                job,
                state if state in ("success", "partial") else "failed",
                result.get("reason", ""),
                done=result.get("completed_units"),
                total=result.get("total_units"),
            )
        return result
    except jobs.Defer as e:
        state = (
            "partial"
            if e.partial
            else ("waiting_report" if "report" in e.reason else "waiting_quota")
        )
        jobs.finish(job, state, e.reason, e.seconds, e.completed_units or None, e.total_units)
        return {"status": state, "job_id": job["id"], "reason": e.reason}
    except Exception as exc:
        jobs.finish(job, "failed", type(exc).__name__)
        raise


def recover(app: Any) -> None:
    for jid in jobs.due_jobs():
        with jobs.transaction() as db:
            j = db.execute(
                "SELECT * FROM jobs WHERE id=? AND active AND lease<=? AND due<=?",
                (jid, time.time(), time.time()),
            ).fetchone()
            if (
                not j
                or j["published_until"] > time.time()
                or mode(jobs.group_for(j["dataset"]), scope=j["scope"]) != "enforce"
            ):
                continue
            db.execute("UPDATE jobs SET published_until=? WHERE id=?", (time.time() + 60, jid))
        if j["reason"] == "rebuild_pending":
            app.send_task("tasks.ozon_collect.rebuild", args=[jid], queue="etl")
        else:
            app.send_task(j["task"], kwargs=json.loads(j["args"]), headers={"ozon_resume": jid})


def rebuild(job: dict[str, Any]) -> None:
    from app.tasks.marts import build_marts_backfill_days
    from app.tasks.transforms import transform_backfill_days

    args = json.loads(job["args"])
    days = int(args.get("days") or 14)
    if args.get("date_from"):
        days = max(days, (moscow_today() - date.fromisoformat(args["date_from"])).days + 1)
    try:
        for step in (transform_backfill_days, build_marts_backfill_days):
            if step(days=days)["status"] != "success":
                jobs.finish(job, "queued", "rebuild_pending", 30)
                return
    except Exception:
        jobs.finish(job, "queued", "rebuild_pending", 120)
        raise
    jobs.finish(job, "success")
