"""Shared runtime helpers for workers."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from uuid import uuid4

import clickhouse_connect
from app.utils.metrics import observe_task
from redis import Redis

from collectors.common.redaction import sanitize_error_message
from common.redis_url import build_redis_url


@lru_cache(maxsize=1)
def get_ch_client() -> clickhouse_connect.driver.Client:
    return clickhouse_connect.get_client(
        host=os.getenv("CH_HOST", "localhost"),
        port=int(os.getenv("CH_PORT", "8123")),
        username=os.getenv("CH_USER", "default"),
        password=os.getenv("CH_PASSWORD", ""),
        database=os.getenv("CH_DB", "mp_analytics"),
        connect_timeout=15,
        send_receive_timeout=120,
        autogenerate_session_id=False,
    )


@lru_cache(maxsize=1)
def get_redis_client() -> Redis:
    url = build_redis_url(
        os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        os.getenv("REDIS_PASSWORD", ""),
        os.getenv("REDIS_USERNAME", ""),
    )
    return Redis.from_url(url, socket_timeout=10, socket_connect_timeout=5)


def new_run_context() -> tuple[str, datetime]:
    return str(uuid4()), datetime.now(UTC)


def log_task_run(
    client: clickhouse_connect.driver.Client,
    task_name: str,
    run_id: str,
    started_at: datetime,
    status: str,
    rows_ingested: int,
    message: str,
    meta: dict[str, Any] | None = None,
) -> None:
    # aware datetimes: the driver converts them to the server's timezone, while a naive one
    # is taken as server-local time and shifts by the server's UTC offset
    finished_at_utc = datetime.now(UTC)
    started_at_utc = started_at if started_at.tzinfo else started_at.replace(tzinfo=UTC)
    payload = meta or {}
    client.command(
        """
        INSERT INTO sys_task_runs
        (task_name, run_id, started_at, finished_at, status, rows_ingested, message, meta_json)
        VALUES (
            %(task_name)s, %(run_id)s, %(started_at)s, %(finished_at)s,
            %(status)s, %(rows_ingested)s, %(message)s, %(meta_json)s
        )
        """,
        parameters={
            "task_name": task_name,
            "run_id": run_id,
            "started_at": started_at_utc,
            "finished_at": finished_at_utc,
            "status": status,
            "rows_ingested": rows_ingested,
            "message": sanitize_error_message(message, max_len=1000)
            if status in {"error", "failed", "warning"}
            else message,
            "meta_json": json.dumps(payload, ensure_ascii=True),
        },
    )
    observe_task(
        task_name=task_name, status=status, started_at=started_at, finished_at=finished_at_utc
    )
