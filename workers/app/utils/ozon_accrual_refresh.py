"""Reconcile a complete day of Seller API accruals without losing historical evidence."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from common.ozon_finance_control import balance_accrued, source_amount

LOGGER = structlog.get_logger(__name__)


def reconcile_accrual_day(
    ch: Any,
    *,
    account_id: str,
    day: date,
    run_id: str,
    records: list[dict[str, Any]],
    get_balance: Callable[[], Any],
) -> bool:
    """After complete canonical insert, remove older serving versions, never history.

    Same date + ID at another timestamp is the same logical accrual. An ID that
    disappeared from the new API response is only superseded if the fresh day's
    non-empty raw total independently matches fresh Ozon balance. On mismatch keep
    absent IDs and return incomplete. An explicitly empty new report may not erase
    old accruals. The collector holds the account lock throughout.
    """
    expected = {str(r["accrual_id"]) for r in records}
    canonical = int(
        datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo("Europe/Moscow")).timestamp()
    )
    day_where = (
        "account_id={aid:String} AND source='accrual_by_day' "
        "AND substring(JSONExtractString(payload,'date'),1,10)={day:String}"
    )
    params = {
        "aid": account_id,
        "day": day.isoformat(),
        "canonical": canonical,
        "ids": sorted(expected),
        "run_id": run_id,
    }
    before = ch.query(
        "SELECT operation_id,toUnixTimestamp(operation_ts) FROM raw_ozon_finance_ops FINAL WHERE "
        + day_where,
        parameters=params,
    ).result_rows
    current = {
        str(key) for key, stamp in before if int(stamp) == canonical and str(key) in expected
    }
    if current != expected:
        return False
    missing = {str(key) for key, _ in before} - expected
    duplicate_versions = any(
        str(key) in expected and int(stamp) != canonical for key, stamp in before
    )
    if not missing and not duplicate_versions:
        return True
    verified = not missing
    proof = "same_day_same_id_replaced"
    if missing and records:
        fresh_total = sum((source_amount(r.get("total_amount")) for r in records), Decimal(0))
        try:
            balance = balance_accrued(get_balance())
            verified = fresh_total == balance
            if verified:
                proof = f"fresh_balance={balance}"
        except Exception as exc:
            LOGGER.warning(
                "ozon_accrual_refresh_balance_unavailable",
                account_id=account_id,
                day=str(day),
                error_type=type(exc).__name__,
            )
    predicate = day_where + (
        (
            " AND NOT (toUnixTimestamp(operation_ts)={canonical:UInt32}"
            " AND operation_id IN {ids:Array(String)})"
        )
        if verified
        else (
            " AND operation_id IN {ids:Array(String)}"
            " AND toUnixTimestamp(operation_ts)!={canonical:UInt32}"
        )
    )
    count = int(
        ch.query(
            "SELECT count() FROM raw_ozon_finance_ops FINAL WHERE " + predicate, parameters=params
        ).result_rows[0][0]
    )
    if count:
        columns = (
            "ingested_at,run_id,account_id,operation_id,operation_ts,"
            "type,amount,currency,payload,source"
        )
        archive_sql = (
            "INSERT INTO raw_ozon_finance_superseded ("
            + columns
            + ",replacement_run_id,source_day,balance_proof) SELECT "
            + columns
            + ",toUUID({run_id:String}),toDate({day:String}),{proof:String}"
            + " FROM raw_ozon_finance_ops FINAL WHERE "
            + predicate
        )
        ch.command(archive_sql, parameters={**params, "proof": proof})
        archived = int(
            ch.query(
                "SELECT count() FROM raw_ozon_finance_superseded"
                " WHERE replacement_run_id=toUUID({run_id:String})"
                " AND account_id={aid:String} AND source_day=toDate({day:String})",
                parameters=params,
            ).result_rows[0][0]
        )
        if archived < count:
            raise RuntimeError("Obsolete Ozon accruals were not fully archived")
        ch.command(
            "ALTER TABLE raw_ozon_finance_ops DELETE WHERE "
            + predicate
            + " SETTINGS mutations_sync=2",
            parameters=params,
        )
        if ch.query(
            "SELECT count() FROM raw_ozon_finance_ops FINAL WHERE " + predicate, parameters=params
        ).result_rows[0][0]:
            raise RuntimeError("Obsolete Ozon accruals still present")
    if not verified:
        LOGGER.warning(
            "ozon_accrual_refresh_unverified_absent_ids",
            account_id=account_id,
            day=str(day),
            count=len(missing),
        )
    return verified
