"""One admission per physical Ozon request, no Celery worker sleeps."""

from __future__ import annotations

import contextlib
import json
import math
import os
import random
import time
import zlib
from functools import lru_cache
from typing import Any

import httpx
from redis import Redis, RedisError

from collectors.common.retry import parse_retry_after_seconds
from common import ozon_jobs as jobs
from common import ozon_report_quota as reports
from common.ozon_gate import Gate
from common.ozon_policy import Policy, lookup, mode
from common.redis_url import build_redis_url


@lru_cache(maxsize=1)
def gate() -> Gate:
    url = build_redis_url(
        os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        os.getenv("REDIS_PASSWORD", ""),
        os.getenv("REDIS_USERNAME", ""),
    )
    return Gate(Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2))


def wait(seconds: float, reason: str) -> None:
    if jobs.managed():
        raise jobs.Defer(math.ceil(seconds), reason)
    raise RuntimeError("ozon_" + reason)


def retry_delay(response: httpx.Response | None, tries: int, *, stocks: bool = False) -> int:
    status = response.status_code if response is not None else 0
    raw = parse_retry_after_seconds(response) if response is not None else None
    if raw is not None and math.isfinite(raw) and raw > 0:
        return math.ceil(raw)
    if stocks:
        return (120, 240, 480)[min(tries, 2)] if status == 429 else (15, 45)[min(tries, 1)]
    base = (60, 120, 240, 480, 900)[min(tries, 4)] if status == 429 else (5, 15, 45)[min(tries, 2)]
    return math.ceil(base * random.uniform(1, 1.1))


def remember_limit(scope: str, policy: Policy, delay: int, status: int) -> None:
    until = time.time() + delay
    with jobs.transaction() as db:
        db.execute(
            """INSERT INTO pauses VALUES(?,?,?,?,0) ON CONFLICT(scope,operation)
          DO UPDATE SET until=max(until,excluded.until),clean=0,
          pace=CASE WHEN ?=429 THEN min(120000,pace*2) ELSE pace END""",
            (
                scope,
                policy.operation,
                until,
                policy.interval_ms * (2 if status == 429 else 1),
                status,
            ),
        )
    gate().cooldown(scope, policy.operation, delay * 1000)


def execute(
    client: Any, p: Policy, method: str, path: str, headers: Any, params: Any, body: Any
) -> Any:
    if p.kind == "write" and os.getenv("MARKETPLACE_ACTIONS_ENABLED", "false").lower() != "true":
        raise RuntimeError("ozon_writes_disabled")
    job = jobs._current.get()
    owner = getattr(client, "quota_owner", None) or (headers or {}).get("Client-Id")
    if not owner and p.kind == "token":
        owner = (body or {}).get("client_id")
    if not owner:
        raise RuntimeError("missing_ozon_quota_owner")
    scope = jobs.digest([p.api, str(owner)])
    key = jobs.digest(
        [
            scope,
            job["org"] if job else None,
            job["account"] if job else None,
            method,
            path,
            params,
            None if p.kind == "token" else body,
        ]
    )
    cache = job and p.kind == "read" and not path.endswith("/statistics/report")
    priority = job["priority"] if job else "manual"
    rules = p.rules()
    if p.api == "performance":
        rules["performance_daily"] = (100000, 86400000, 0, 100000)
    spent = None
    with jobs.transaction() as db:
        if job:
            jobs.check_owner(db, job)
            if cache:
                hit = db.execute(
                    "SELECT payload FROM packets WHERE job=? AND unit=?", (job["id"], key)
                ).fetchone()
                if hit:
                    return json.loads(zlib.decompress(hit[0]))
            spent = db.execute(
                "SELECT tries FROM attempts WHERE job=? AND unit=?", (job["id"], key)
            ).fetchone()
            if spent and spent[0] < 0:
                raise httpx.HTTPStatusError(
                    "exhausted",
                    request=httpx.Request(method, client.base_url + path),
                    response=httpx.Response(-spent[0]),
                )
        pause = db.execute(
            "SELECT until,pace FROM pauses WHERE scope=? AND operation=?", (scope, p.operation)
        ).fetchone()
    if pause:
        if pause[0] > time.time():
            wait(pause[0] - time.time(), "cooldown")
        rules[p.operation] = (60, 60000, max(p.interval_ms, pause[1]), 1)
    token, ms, reason = gate().acquire(scope, rules, key, priority, lease_ms=120000)
    if not token:
        wait(ms / 1000, reason)
    response = None
    report_token = None
    report_org = None
    try:
        if p.api == "performance" and p.kind == "create":
            report_org = os.getenv("OZON_PERFORMANCE_ORG_ID")
            active = int(os.getenv("OZON_PERFORMANCE_ACTIVE_CAMPAIGNS", "1"))
            campaigns = (body or {}).get("campaigns") or []
            if not report_org:
                raise RuntimeError("missing_ozon_performance_organization")
            report_token, delay, reason = reports.reserve(
                gate().redis, owner, report_org, len(campaigns), active
            )
            if not report_token:
                wait(delay / 1000, reason)
        try:
            response = client._client.request(
                method=method, url=path, headers=headers, params=params, json=body
            )
            status = response.status_code
        except httpx.RequestError:
            status = 0
            if p.kind in ("create", "write"):
                raise RuntimeError("ozon_outcome_unknown") from None
        if report_token and report_org and status == 429:
            gate().redis.eval(
                reports._RELEASE, 2, *reports.keys(owner, report_org)[2:], report_token
            )
        if status == 429 or status >= 500 or status == 0:
            tries = spent[0] if spent else 0
            delay = retry_delay(response, tries, stocks=path == "/v1/analytics/stocks")
            if (
                status == 429
                or path == "/v1/analytics/stocks"
                or (response is not None and response.headers.get("Retry-After"))
            ):
                remember_limit(scope, p, delay, status)
            if p.kind == "write" or (p.kind == "create" and status != 429):
                raise RuntimeError("ozon_outcome_unknown")
            if job:
                exhausted = tries >= (
                    (3 if status == 429 else 2)
                    if path == "/v1/analytics/stocks"
                    else (5 if status == 429 else 3)
                )
                with jobs.transaction() as db:
                    jobs.check_owner(db, job)
                    db.execute(
                        "INSERT OR REPLACE INTO attempts VALUES(?,?,?)",
                        (job["id"], key, -(status or 503) if exhausted else tries + 1),
                    )
                if not exhausted:
                    wait(delay, "http_" + str(status or "timeout"))
            if response is None:
                raise RuntimeError("ozon_transport_timeout")
        if response is None:
            raise RuntimeError("ozon_transport_timeout")
        response.raise_for_status()
        value = response.json() if response.content else None
        if report_token and isinstance(value, dict) and value.get("UUID"):
            reports.bind(gate().redis, owner, value["UUID"], report_token)
        if (
            p.api == "performance"
            and p.kind == "poll"
            and isinstance(value, dict)
            and str(value.get("state", "")).upper()
            in (
                "OK",
                "FAILED",
                "ERROR",
                "CANCELLED",
                "NOT_FOUND",
                "EXPIRED",
            )
        ):
            org = os.getenv("OZON_PERFORMANCE_ORG_ID")
            if org:
                reports.release(gate().redis, owner, org, path.rsplit("/", 1)[-1])
        if pause:
            with jobs.transaction() as db:
                db.execute(
                    "UPDATE pauses SET clean=(clean+1)%2,"
                    "pace=CASE WHEN clean>=1 THEN max(?,cast(pace*0.9 AS INTEGER)) ELSE pace END "
                    "WHERE scope=? AND operation=? AND until<=?",
                    (p.interval_ms, scope, p.operation, time.time()),
                )
        if cache and job is not None:
            payload = zlib.compress(json.dumps(value, ensure_ascii=False).encode())
            with jobs.transaction() as db:
                jobs.check_owner(db, job)
                db.execute(
                    "INSERT OR REPLACE INTO packets VALUES(?,?,?)", (job["id"], key, payload)
                )
                db.execute(
                    "UPDATE jobs SET first=coalesce(first,?),updated=?,done=done+? WHERE id=?",
                    (time.time(), time.time(), int(path == "/v1/analytics/stocks"), job["id"]),
                )
        return value
    finally:
        with contextlib.suppress(RedisError):
            gate().release(scope, token)


def route(client: Any, method: str, path: str, headers: Any, params: Any, body: Any) -> Any:
    api = "performance" if client.marketplace == "ozon_performance" else "seller"
    p = lookup(api, method, path)
    if p is None:
        if jobs.managed() or any(
            k.startswith("OZON_QUOTA_") and v in ("enforce", "pause") for k, v in os.environ.items()
        ):
            raise RuntimeError("unregistered_ozon_operation")
        return NotImplemented
    owner = getattr(client, "quota_owner", None) or (headers or {}).get("Client-Id")
    if not owner and p.kind == "token":
        owner = (body or {}).get("client_id")
    selected = mode(p.group, owner)
    if selected == "pause":
        wait(60, "paused")
    if selected != "enforce" and not jobs.managed():
        return NotImplemented
    try:
        return execute(client, p, method, path, headers, params, body)
    except RedisError:
        wait(60, "redis_unavailable")
