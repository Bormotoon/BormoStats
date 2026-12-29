"""Single-host, durable Ozon outbox. Redis arbitrates network calls, never owns progress."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

_current = ContextVar("ozon_job", default=None)
PRIORITIES = ("manual", "scheduled", "history")
LIVE = ("queued", "running", "waiting_quota", "waiting_report", "partial")
LEASE = 300


class Defer(BaseException):
    """Control flow across collectors which catch Exception for task failures."""

    def __init__(self, seconds, reason, partial=False, completed_units=0, total_units=None):
        self.seconds = max(1, seconds)
        self.reason = reason
        self.partial = partial
        self.completed_units = completed_units
        self.total_units = total_units
        super().__init__(reason)


def managed():
    return _current.get() is not None


def job_id():
    return (_current.get() or {}).get("id", "")


def db_path():
    return Path(
        os.getenv("OZON_QUOTA_DB", str(Path.home() / ".local/state/bormostats/ozon.sqlite3"))
    )


@contextmanager
def transaction():
    path = db_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=8)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("PRAGMA user_version").fetchone()[0]:
                for sql in SCHEMA:
                    db.execute(sql)
                db.execute("PRAGMA user_version=1")
            yield db


SCHEMA = (
    """CREATE TABLE jobs(id TEXT PRIMARY KEY, fingerprint TEXT,org TEXT,account TEXT,dataset TEXT,
task TEXT,args TEXT,priority TEXT,state TEXT,due REAL,lease REAL,version INTEGER,
created REAL,updated REAL,first REAL,reason TEXT,done INTEGER,total INTEGER,active INTEGER,
scope TEXT,interval_s INTEGER,published_until REAL DEFAULT 0)""",
    "CREATE UNIQUE INDEX live ON jobs(fingerprint) WHERE active=1",
    "CREATE INDEX waiting ON jobs(active,due,lease)",
    "CREATE INDEX pane ON jobs(org,account,dataset,updated)",
    "CREATE TABLE requests(request TEXT,job TEXT,PRIMARY KEY(request,job))",
    "CREATE TABLE attempts(job TEXT,unit TEXT,tries INTEGER,PRIMARY KEY(job,unit))",
    "CREATE TABLE pauses(scope TEXT,operation TEXT,until REAL,"
    "pace INTEGER,clean INTEGER,PRIMARY KEY(scope,operation))",
    "CREATE TABLE packets(job TEXT,unit TEXT,payload BLOB,PRIMARY KEY(job,unit))",
    "CREATE TABLE events(job TEXT,stamp REAL,state TEXT,reason TEXT)",
    "CREATE TABLE heartbeat(name TEXT PRIMARY KEY,stamp REAL)",
)


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


def iso(t):
    return datetime.fromtimestamp(t, UTC).isoformat() if t else None


def dataset_for(task):
    name = task.split(".")[-1]
    for part, ds in (
        ("sku_ad", "ads_sku"),
        ("postings", "orders"),
        ("finance_balance", "balance"),
        ("finance", "finance"),
        ("stocks", "stocks"),
        ("catalog", "catalog"),
        ("cis_buyouts", "cis_buyouts"),
        ("campaigns", "campaigns"),
        ("ads", "ads"),
        ("realization", "realization"),
    ):
        if part in name:
            return ds
    return ""


def group_for(ds):
    return {
        "ads_sku": "ads",
        "campaigns": "ads",
        "balance": "finance",
        "cis_buyouts": "finance",
        "realization": "finance",
    }.get(ds, ds)


def enqueue(org, account, scope, task, args, priority, request, interval_s=3600):
    ds = dataset_for(task)
    assert ds and priority in PRIORITIES
    now = time.time()
    key = digest([org, account, scope, task, args])
    with transaction() as db:
        old = db.execute(
            "SELECT job FROM requests WHERE request=? AND job IN ("
            "SELECT id FROM jobs WHERE fingerprint=?)",
            (request, key),
        ).fetchone()
        if old:
            return old[0]
        row = db.execute(
            "SELECT id,priority FROM jobs WHERE fingerprint=? AND active=1", (key,)
        ).fetchone()
        if row:
            jid = row["id"]
            if PRIORITIES.index(priority) < PRIORITIES.index(row["priority"]):
                db.execute("UPDATE jobs SET priority=? WHERE id=?", (priority, jid))
        else:
            jid = uuid4().hex
            db.execute(
                """INSERT INTO jobs
                VALUES(?,?,?,?,?,?,?,?, 'queued',?,0,0,?,?,NULL,'',0,NULL,1,?,?,0)""",
                (
                    jid,
                    key,
                    org,
                    account,
                    ds,
                    task,
                    json.dumps(args),
                    priority,
                    now,
                    now,
                    now,
                    scope,
                    interval_s,
                ),
            )
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (jid, now, "queued", ""))
        db.execute("INSERT INTO requests VALUES(?,?)", (request, jid))
        return jid


def claim(jid, *, rebuilding=False):
    now = time.time()
    with transaction() as db:
        row = db.execute(
            "SELECT * FROM jobs WHERE id=? AND active AND due<=? AND lease<=?", (jid, now, now)
        ).fetchone()
        if not row or (row["reason"] == "rebuild_pending") != rebuilding:
            return None
        if (
            not rebuilding
            and row["dataset"] in ("stocks", "prices", "catalog")
            and row["first"]
            and now - row["first"] >= row["interval_s"]
        ):
            for table in ("packets", "attempts"):
                db.execute(f"DELETE FROM {table} WHERE job=?", (jid,))
            db.execute("UPDATE jobs SET first=NULL,done=0,total=NULL,reason='' WHERE id=?", (jid,))
        db.execute(
            "UPDATE jobs SET version=version+1,state='running',lease=?,updated=? WHERE id=?",
            (now + LEASE, now, jid),
        )
        return dict(db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())


def check_owner(db, j):
    if not db.execute(
        "UPDATE jobs SET lease=? WHERE id=? AND version=? "
        "AND active AND state='running' AND lease>?",
        (time.time() + LEASE, j["id"], j["version"], time.time()),
    ).rowcount:
        raise RuntimeError("stale_ozon_lease")


def finish(j, state, reason="", delay=None, done=None, total=None):
    now = time.time()
    with transaction() as db:
        check_owner(db, j)
        db.execute(
            """UPDATE jobs SET state=?,reason=?,published_until=0,due=?,updated=?,lease=0,active=?,
            done=coalesce(?,done),total=coalesce(?,total) WHERE id=?""",
            (
                state,
                reason,
                now + delay if delay is not None else 0,
                now,
                int(delay is not None),
                done,
                total,
                j["id"],
            ),
        )
        db.execute("INSERT INTO events VALUES(?,?,?,?)", (j["id"], now, state, reason))
        if delay is None:
            db.execute("DELETE FROM packets WHERE job=?", (j["id"],))
            db.execute("DELETE FROM attempts WHERE job=?", (j["id"],))


def due_jobs():
    now = time.time()
    with transaction() as db:
        db.execute("INSERT OR REPLACE INTO heartbeat VALUES('ozon',?)", (now,))
        rows = db.execute(
            """SELECT id FROM jobs WHERE active AND due<=? AND lease<=? AND published_until<=?
                         ORDER BY due,created LIMIT 40""",
            (now, now, now),
        ).fetchall()
        return [r[0] for r in rows]


def status_for(organization_id, account_id):
    if not db_path().exists() or not organization_id or not account_id:
        return {}
    result = {}
    with closing(sqlite3.connect(db_path().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("PRAGMA user_version").fetchone()[0]:
            return {}
        heart = db.execute("SELECT stamp FROM heartbeat WHERE name='ozon'").fetchone()
        for j in db.execute(
            "SELECT * FROM jobs WHERE org=? AND account=? ORDER BY active DESC,updated DESC",
            (organization_id, account_id),
        ):
            ds = j["dataset"]
            if ds in result:
                continue
            missing = (
                j["active"] and time.time() - max(j["created"], heart[0] if heart else 0) > 180
            )
            result[ds] = dict(
                job_id=j["id"],
                status="failed" if missing else j["state"],
                reason_code="worker_unavailable" if missing else j["reason"],
                completed_units=j["done"],
                total_units=j["total"],
                unit_type="пакетов" if ds == "stocks" else "частей",
                updated_at=iso(j["updated"]),
                next_attempt_at=iso(j["due"]) if j["active"] and j["state"] != "running" else None,
                data_as_of=iso(j["first"]),
                source="v4" if j["reason"] == "fallback" else "ozon",
                coverage="partial" if j["state"] == "partial" else None,
            )
    return result


@contextmanager
def context(job):
    token = _current.set(job)
    try:
        yield
    finally:
        _current.reset(token)
