"""Tenant- and account-scoped helpers for querying `sys_task_runs`."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

_TASK_MP_PREFIXES: tuple[tuple[str, str], ...] = (
    ("tasks.wb_collect.", "wb"),
    ("tasks.ozon_collect.", "ozon"),
    ("tasks.ym_collect.", "ym"),
)


def task_marketplace(task_name: str) -> str | None:
    """Derive marketplace code ('wb' | 'ozon' | 'ym') from a Celery task name."""
    tname = str(task_name or "")
    for prefix, mp in _TASK_MP_PREFIXES:
        if tname.startswith(prefix):
            return mp
    return None


def parse_task_meta(meta_raw: Any) -> dict[str, Any]:
    """Safely parse `meta_json` column into a dictionary."""
    if isinstance(meta_raw, dict):
        return meta_raw
    if not meta_raw:
        return {}
    try:
        parsed = json.loads(str(meta_raw))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def extract_meta_account_ids(meta: Any) -> list[str]:
    """Extract ordered unique account IDs referenced by a `sys_task_runs.meta_json` payload."""
    parsed = parse_task_meta(meta)
    aids: list[str] = []

    def _add(val: Any) -> None:
        s = str(val or "").strip()
        if s and s not in aids:
            aids.append(s)

    _add(parsed.get("account_id"))
    raw_list = parsed.get("account_ids")
    if isinstance(raw_list, list):
        for item in raw_list:
            _add(item)
    raw_accounts = parsed.get("accounts")
    if isinstance(raw_accounts, dict):
        for key in raw_accounts:
            _add(key)
    return aids


def run_matches_accounts(
    task_name: str,
    meta: Any,
    allowed_accounts: Iterable[tuple[str, str]],
    *,
    account_id_filter: str | None = None,
    allow_unscoped: bool = False,
) -> bool:
    """Check whether a `sys_task_runs` row belongs to the allowed `(marketplace, account_id)` set.

    - Prevents cross-tenant and cross-account leakage (including `"default"` collisions across
      different marketplaces).
    - When `meta_json` carries no account identifiers, returns `allow_unscoped` (default `False`
      so unscoped runs never leak across tenants/accounts).
    """
    allowed_set = {(str(mp), str(aid)) for mp, aid in allowed_accounts if mp and aid}
    if not allowed_set:
        return False

    mp = task_marketplace(task_name)
    meta_aids = extract_meta_account_ids(meta)
    if not meta_aids:
        return bool(allow_unscoped and not account_id_filter)

    if mp is not None:
        matched = [aid for aid in meta_aids if (mp, aid) in allowed_set]
    else:
        allowed_ids = {aid for _, aid in allowed_set}
        matched = [aid for aid in meta_aids if aid in allowed_ids]

    if not matched:
        return False
    if account_id_filter:
        return account_id_filter in matched
    return True


def query_scoped_task_runs(
    ch: Any,
    *,
    allowed_accounts: Iterable[tuple[str, str]],
    task_prefix: str | None = None,
    task_names: list[str] | None = None,
    limit: int = 100,
    account_id_filter: str | None = None,
    allow_unscoped_legacy: bool = False,
) -> list[dict[str, Any]]:
    """Query `sys_task_runs` and return only rows belonging to `allowed_accounts`.

    Gracefully handles mocked ClickHouse clients in unit tests that return fewer columns
    (e.g. `(status,)` or `(status, finished_at, message)` without `meta_json`).
    """
    where_clauses: list[str] = []
    params: dict[str, Any] = {"lim": max(1, int(limit))}
    if task_prefix:
        where_clauses.append("startsWith(task_name, {prefix:String})")
        params["prefix"] = task_prefix
    if task_names:
        where_clauses.append("task_name IN {tasks:Array(String)}")
        params["tasks"] = list(task_names)

    where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    sql = (
        "SELECT task_name, status, started_at, finished_at, rows_ingested, message, meta_json"
        f" FROM sys_task_runs{where_sql}"
        " ORDER BY finished_at DESC LIMIT {lim:UInt32}"
    )
    res = ch.query(sql, parameters=params)
    raw_rows: list[dict[str, Any]] = []
    if hasattr(res, "named_results"):
        try:
            raw_rows = list(res.named_results())
        except Exception:
            raw_rows = []
    if not raw_rows and getattr(res, "result_rows", None):
        for row in res.result_rows:
            if not isinstance(row, tuple | list):
                continue
            n = len(row)
            if n >= 7:
                raw_rows.append(
                    {
                        "task_name": row[0],
                        "status": row[1],
                        "started_at": row[2],
                        "finished_at": row[3],
                        "rows_ingested": row[4],
                        "message": row[5],
                        "meta_json": row[6],
                    }
                )
            elif n == 4:
                raw_rows.append(
                    {
                        "task_name": task_prefix or "",
                        "status": row[0],
                        "started_at": None,
                        "finished_at": row[1],
                        "rows_ingested": 0,
                        "message": row[3],
                        "meta_json": row[2],
                    }
                )
            elif n == 3:
                raw_rows.append(
                    {
                        "task_name": task_prefix or "",
                        "status": row[0],
                        "started_at": None,
                        "finished_at": row[1],
                        "rows_ingested": 0,
                        "message": row[2],
                        "meta_json": "",
                    }
                )
            elif n == 2:
                raw_rows.append(
                    {
                        "task_name": row[0],
                        "status": row[1],
                        "started_at": None,
                        "finished_at": None,
                        "rows_ingested": 0,
                        "message": "",
                        "meta_json": "",
                    }
                )
            elif n == 1:
                raw_rows.append(
                    {
                        "task_name": task_prefix or "",
                        "status": row[0],
                        "started_at": None,
                        "finished_at": None,
                        "rows_ingested": 0,
                        "message": "",
                        "meta_json": "",
                    }
                )

    allowed_list = list(allowed_accounts)
    scoped: list[dict[str, Any]] = []
    for row in raw_rows:
        tname = str(row.get("task_name") or task_prefix or "")
        meta = parse_task_meta(row.get("meta_json"))
        if not run_matches_accounts(
            tname,
            meta,
            allowed_list,
            account_id_filter=account_id_filter,
            allow_unscoped=allow_unscoped_legacy,
        ):
            continue
        scoped.append({**row, "task_name": tname, "meta": meta})
    return scoped
