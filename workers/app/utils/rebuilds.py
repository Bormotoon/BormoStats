"""Helpers for serializing and atomically executing rebuild jobs."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from datetime import date, timedelta
from typing import Any

from app.utils.locking import LockHandle, lock_scope
from redis import Redis

from common.dates_msk import moscow_today

LOGGER = logging.getLogger("workers.rebuilds")
REBUILD_PIPELINE_SOURCE = "rebuild_pipeline"
REBUILD_ACCOUNT_ID = "global"
REBUILD_LOCK_TTL_SECONDS = 7200


def atomic_replace_partitions(
    client: Any,
    table_name: str,
    sql_scripts: Sequence[str],
    *,
    days: int,
    today: date | None = None,
) -> list[str]:
    """Rebuild ``table_name`` atomically via ``<table_name>__staging`` + ``REPLACE PARTITION``.

    Extends ``days`` back to the 1st of the earliest touched Moscow month so
    ``ALTER TABLE <table> REPLACE PARTITION '<YYYYMM>' FROM <table>__staging`` never
    drops earlier days of that month, and concurrent readers never observe empty rows.
    """
    ref_day = today or moscow_today()
    earliest_day = ref_day - timedelta(days=max(1, days))
    month_start = earliest_day.replace(day=1)
    full_days = max(days, (ref_day - month_start).days)

    staging = f"{table_name}__staging"
    client.command(f"DROP TABLE IF EXISTS {staging}")
    client.command(f"CREATE TABLE {staging} AS {table_name}")

    try:
        insert_re = re.compile(rf"\bINSERT\s+INTO\s+{re.escape(table_name)}\b", re.IGNORECASE)
        for sql in sql_scripts:
            rewritten = insert_re.sub(f"INSERT INTO {staging}", sql, count=1)
            client.command(rewritten, parameters={"days": full_days})

        partitions: list[str] = []
        cur = month_start
        end_month = ref_day.replace(day=1)
        while cur <= end_month:
            partitions.append(cur.strftime("%Y%m"))
            cur = date(cur.year + 1, 1, 1) if cur.month == 12 else date(cur.year, cur.month + 1, 1)

        # ClickHouse 26.11 rejects an empty source. Preserve any existing partition.
        if hasattr(client, "query"):
            active = client.query(f"SELECT DISTINCT _partition_id FROM {staging}").result_rows
            available = {str(row[0]) for row in active}
            skipped = [part for part in partitions if part not in available]
            if skipped:
                LOGGER.warning(
                    "rebuild_empty_staging_partitions_preserved table=%s skipped=%s",
                    table_name,
                    skipped,
                )
            partitions = [part for part in partitions if part in available]
        for part in partitions:
            client.command(f"ALTER TABLE {table_name} REPLACE PARTITION '{part}' FROM {staging}")
        return partitions
    finally:
        client.command(f"DROP TABLE IF EXISTS {staging}")


@contextmanager
def rebuild_task_scope(
    redis_client: Redis,
    task_lock_source: str,
    *,
    ttl_seconds: int = REBUILD_LOCK_TTL_SECONDS,
) -> Iterator[tuple[LockHandle, LockHandle]]:
    """Acquire both the shared rebuild lock and the task-specific lock."""
    with ExitStack() as stack:
        pipeline_lock = stack.enter_context(
            lock_scope(
                redis_client=redis_client,
                source=REBUILD_PIPELINE_SOURCE,
                account_id=REBUILD_ACCOUNT_ID,
                ttl_seconds=ttl_seconds,
                auto_renew=True,
            )
        )
        task_lock = stack.enter_context(
            lock_scope(
                redis_client=redis_client,
                source=task_lock_source,
                account_id=REBUILD_ACCOUNT_ID,
                ttl_seconds=ttl_seconds,
                auto_renew=True,
            )
        )
        yield pipeline_lock, task_lock
