"""Durable links between finance imports, service subscribers and retries."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from typing import Any

from common.ym_quota import db_path, transaction


def _schema(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS ym_finance_parts(
        parent TEXT, part TEXT, scope TEXT, start TEXT, end TEXT, owner TEXT,
        result TEXT, active INTEGER, touched REAL, PRIMARY KEY(parent, part))""")
    db.execute("CREATE INDEX IF NOT EXISTS ym_part_match ON ym_finance_parts(start,end,active)")
    db.execute("CREATE INDEX IF NOT EXISTS ym_part_owner ON ym_finance_parts(owner,part)")
    db.execute("CREATE TABLE IF NOT EXISTS ym_finance_alias(run TEXT PRIMARY KEY,parent TEXT)")


def claim(
    parent: str, part: str, scope: dict[str, Any], start: str, end: str, resume: bool = False
) -> dict[str, Any] | None:
    """Return a cached result for a duplicate, or None to authorize work."""
    key = json.dumps(scope, sort_keys=True)
    now = time.time()
    with transaction() as db:
        _schema(db)
        existing = db.execute("SELECT * FROM ym_finance_parts WHERE parent=?", (parent,)).fetchall()
        for row in existing:
            if row["scope"] != key:
                raise ValueError("ym_finance_scope_mismatch")
            if row["part"] == part:
                result: dict[str, Any] = json.loads(row["result"])
                if not resume or row["owner"] != parent or not row["active"]:
                    return result
                return None

        owner = parent
        result = {"status": "pending", "reason": "in_progress"}
        if part == "services":
            for match in db.execute(
                """SELECT * FROM ym_finance_parts WHERE part='services'
                   AND start=? AND end=? AND active=1 AND parent=owner AND touched>?""",
                (start, end, now - 3600),
            ):
                # All stores and one explicit store can have identical recipient sets.
                other = json.loads(match["scope"])
                if scope.get("targets"):
                    other["account_id"] = scope["account_id"]
                if json.dumps(other, sort_keys=True) != key:
                    continue
                owner = match["owner"]
                result = json.loads(match["result"])
                break
        db.execute(
            "INSERT INTO ym_finance_parts VALUES(?,?,?,?,?,?,?,?,?)",
            (parent, part, key, start, end, owner, json.dumps(result), 1, now),
        )
        return result if owner != parent else None


def alias(parent: str, run_id: str) -> None:
    with transaction() as db:
        db.execute("INSERT OR IGNORE INTO ym_finance_alias VALUES(?,?)", (run_id, parent))


def main_ready(parent: str | None, result: dict[str, Any]) -> None:
    """Keep the public run partial while its children are being registered."""
    if not parent or not result.get("run_id"):
        return
    with transaction() as db:
        db.execute(
            "INSERT OR IGNORE INTO ym_finance_alias VALUES(?,?)", (str(result["run_id"]), parent)
        )
        db.execute(
            """UPDATE ym_finance_parts SET start=coalesce(?,start),end=coalesce(?,end)
               WHERE parent=? AND part='main' AND result LIKE '%in_progress%'""",
            (result.get("requested_from"), result.get("requested_to"), parent),
        )


def finish(parent: str, part: str, result: dict[str, Any]) -> None:
    summary = {
        k: result[k]
        for k in (
            "status",
            "reason",
            "message",
            "rows",
            "run_id",
            "next_retry_at",
            "retry_scheduled",
            "requested_from",
            "requested_to",
            "remaining_from",
            "remaining_to",
            "min_event_date",
        )
        if k in result
    }
    if not summary.get("retry_scheduled", True):
        summary.pop("next_retry_at", None)
    if summary.get("status") != "success" and not summary.get("reason"):
        summary["reason"] = summary.get("status") or "unknown"
    active = bool(summary.get("next_retry_at") or result.get("retry_pending"))
    with transaction() as db:
        db.execute(
            """UPDATE ym_finance_parts SET result=?,active=?,touched=?,
               start=min(start,coalesce(?,start)),end=max(end,coalesce(?,end))
               WHERE owner=? AND part=? AND active=1""",
            (
                json.dumps(summary, default=str),
                int(active),
                time.time(),
                result.get("requested_from"),
                result.get("requested_to"),
                parent,
                part,
            ),
        )
        if summary.get("run_id"):
            db.execute(
                "INSERT OR IGNORE INTO ym_finance_alias VALUES(?,?)",
                (str(summary["run_id"]), parent),
            )


def _read(db: sqlite3.Connection, parent: str) -> dict[str, Any] | None:
    rows = db.execute("SELECT * FROM ym_finance_parts WHERE parent=?", (parent,)).fetchall()
    if not rows:
        return None
    parts = {
        row["part"]: {"date_from": row["start"], "date_to": row["end"], **json.loads(row["result"])}
        for row in rows
    }
    states = {v["status"] for v in parts.values()}
    if states == {"pending"}:
        status = "partial"
    elif len(states) == 1:
        status = next(iter(states))
    elif states & {"partial", "success"}:
        status = "partial"
    elif "failed" in states:
        status = "failed"
    elif "rate_limited" in states:
        status = "rate_limited"
    else:
        status = "partial"
    scope = json.loads(rows[0]["scope"])
    return {
        "parent_id": parent,
        "organization_id": scope["organization_id"],
        "account_id": scope["account_id"],
        "status": status,
        "parts": parts,
        "main_status": parts.get("main", {}).get("status"),
        "next_retry_at": min(
            (v["next_retry_at"] for v in parts.values() if v.get("next_retry_at")), default=None
        ),
    }


def finance_run(parent_id: str) -> dict[str, Any] | None:
    with transaction() as db:
        _schema(db)
        return _read(db, parent_id)


def finance_run_for_main(run_id: str) -> dict[str, Any] | None:
    if not db_path().exists():
        return None
    with closing(
        sqlite3.connect(db_path().resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ym_finance_alias'").fetchone():
            return None
        row = db.execute(
            "SELECT parent FROM ym_finance_alias WHERE run=?", (str(run_id),)
        ).fetchone()
        return _read(db, row["parent"]) if row else None
