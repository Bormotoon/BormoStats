"""Local installation: one durable journal shared by API, beat and worker processes."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

resume_id: ContextVar[str | None] = ContextVar("ym_resume", default=None)
NET = "united-netting"
SERVICES = "united-marketplace-services"


def enabled(business_id: str) -> bool:
    allow = os.getenv("YM_QUOTA_BUSINESSES")
    if allow is None:
        path = db_path().with_name("ym-businesses")
        allow = path.read_text().strip() if path.exists() else ""
    tokens = {item.strip() for item in allow.split(",") if item.strip()}
    return bool(business_id) and ("*" in tokens or str(business_id).strip() in tokens)


def db_path() -> Path:
    return Path(
        os.getenv("YM_QUOTA_DB", str(Path.home() / ".local/state/bormostats/ym.sqlite3"))
    ).expanduser()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=10)) as db:
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        deadline = time.monotonic() + 10
        while True:
            try:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA busy_timeout=10000")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS limits
                (scope TEXT PRIMARY KEY, until REAL NOT NULL, blocked REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS tickets
                (id TEXT PRIMARY KEY, scope TEXT, created REAL, queued INTEGER,
                 report TEXT, expires REAL, attempts INTEGER DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS outbox
                (id TEXT PRIMARY KEY, task TEXT, args TEXT, due REAL, lease REAL,
                 business TEXT, org TEXT, ticket TEXT, failures INTEGER DEFAULT 0)""")
            yield db


def interval(kind: str) -> int:
    tier = os.getenv("YM_TARIFF_TIER") or os.getenv("YM_SUBSCRIPTION_TIER") or ""
    medium = tier.strip().lower() in {"medium", "медиум", "ym_medium"}
    if kind == "shows-sales":
        return 360 if medium else 600
    return 60 if medium else 120


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


def read_quota(
    redis_client: Any, business_id: str, report_type: str, organization_id: str = "default"
) -> dict[str, Any] | None:
    if not business_id or report_type not in (NET, SERVICES, "shows-sales"):
        return None
    shows = report_type == "shows-sales"
    if not shows and not enabled(business_id):
        return None
    scope = str(business_id) if shows else f"{organization_id or 'default'}:{business_id}"
    key = f"quota:ym:{report_type}:scope:{scope}"
    try:
        until = float(redis_client.get(key) or 0)
        size = 0
        blocked = 0
        now = time.time()
        if not shows and db_path().exists():
            with closing(
                sqlite3.connect(db_path().resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
            ) as db:
                row = db.execute(
                    "SELECT until,blocked FROM limits WHERE scope=?", (key,)
                ).fetchone()
                if row:
                    until = max(until, row[0])
                    blocked = row[1]
                size = db.execute(
                    "SELECT count(*) FROM tickets WHERE scope=? AND queued=1 AND expires>?",
                    (key, now),
                ).fetchone()[0]
        return dict(
            interval_seconds=interval(report_type),
            server_now=iso(now),
            next_allowed_at=iso(until) if until > now else None,
            reason="rate_limited" if blocked > now else "quota_wait" if until > now else None,
            queue_size=size,
        )
    except Exception:
        return None
