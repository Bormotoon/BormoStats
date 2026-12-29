"""One non-blocking Performance poll per delivery, with campaign/day checkpoints."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from collectors.ozon import sku_ad_reports as reports

CENT = Decimal("0.01")


def _dimension(row: dict[str, Any]) -> tuple[str, str]:
    return (
        row.get("currency") or row.get("currencyCode") or "RUB",
        row.get("expenseType") or "moneySpent",
    )


def reconcile(
    day: date, expected: dict[str, Any], data: dict[str, Any], account_id: str, run_id: str
) -> tuple[dict[str, Any], list[Any]]:
    """Use daily spend as the sole total. Reject conflicting replacements per campaign."""
    coverage = {}
    publish = []
    for cid, (total, dimension) in expected.items():
        block = data.get(cid) or {}
        rows = reports.parse_sku_report_payload({cid: block})
        values = reports.rows_to_clickhouse_tuples(rows, account_id=account_id, run_id=run_id)
        if any(t[2] != day for t in values):
            raise ValueError("Performance row outside requested day")
        detail = sum((reports.decimal_value(t[9]) for t in values), Decimal(0)).quantize(CENT)
        if any(_dimension(r) != dimension for r in rows):
            state = "dimension_conflict"
        elif detail > total or detail < 0:
            state = "amount_conflict"
        elif not values and block.get("errorCode") in (
            "SKU_NOT_SUPPORTED",
            "UNSUPPORTED_CAMPAIGN_TYPE",
        ):
            state = "unsupported"
        elif not values or detail < total:
            state = "gap"
        else:
            state = "complete"
        conflict = state.endswith("conflict")
        coverage[cid] = dict(
            state=state,
            total=str(total),
            detail=str(detail),
            unallocated=None if conflict else str(total - detail),
            dimension=dimension,
        )
        if not conflict:
            publish.extend(values)
    return coverage, publish


def _publish(
    ch: Any,
    account_id: str,
    day: date,
    run_id: str,
    values: list[Any],
    coverage: dict[str, Any],
    columns: list[str],
) -> int:
    if not values:
        return 0
    existing = ch.query(
        "SELECT campaign_id, sku, cost FROM raw_ozon_sku_ad_reports FINAL"
        " WHERE account_id={account:String} AND day={day:Date}"
        " AND campaign_id IN {ids:Array(String)}",
        parameters={"account": account_id, "day": day, "ids": sorted({t[3] for t in values})},
    ).result_rows
    previous: dict[str, dict[str, Any]] = defaultdict(dict)
    for cid, sku, cost in existing:
        previous[cid][sku] = reports.decimal_value(cost)
    new = defaultdict(set)
    for t in values:
        new[t[3]].add(t[4])
    output: list[Any] = []
    for cid, skus in new.items():
        # A partial response must not erase a better publication or mix two versions.
        if coverage[cid]["state"] == "gap" and sum(previous[cid].values()) > Decimal(
            coverage[cid]["detail"]
        ):
            continue
        output.extend(t for t in values if t[3] == cid)
        for sku in previous[cid].keys() - skus:
            # ReplacingMergeTree has no deletion flag. Supersede stale metrics in the same insert.
            output.append((run_id, account_id, day, cid, sku, "", "", 0, 0, 0, 0, 0, "{}"))
    if output:
        ch.insert("raw_ozon_sku_ad_reports", output, column_names=columns)
    return len(output)


def collect(
    ch: Any,
    client: Any,
    account_id: str,
    start: date,
    stop: date,
    run_id: str,
    columns: list[str],
    lock: Any,
    rebuild: Any,
) -> dict[str, Any]:
    from common.ozon_jobs import Defer, job_id

    days: dict[date, dict[str, Any]] = defaultdict(dict)
    for day, cid, cost, payload in ch.query(
        "SELECT day,campaign_id,cost,payload FROM raw_ozon_ads_daily FINAL"
        " WHERE account_id={account:String} AND day BETWEEN {start:Date} AND {stop:Date}"
        " AND cost != 0 ORDER BY day,campaign_id",
        parameters={"account": account_id, "start": start, "stop": stop},
    ).result_rows:
        days[day][cid] = (
            reports.decimal_value(cost).quantize(CENT),
            _dimension(json.loads(payload or "{}")),
        )
    total = sum(map(len, days.values()))
    done = inserted = 0
    reasons = set()

    def wait(reason: str, seconds: int = 5) -> None:
        raise Defer(
            seconds, reason, partial=bool(done or inserted), completed_units=done, total_units=total
        )

    for day, expected in days.items():
        for group in reports.group_campaigns_into_batches(sorted(expected)):
            campaigns = group
            for attempt in range(2):
                lock.ensure_held()
                key = reports.cache_key(account_id, campaigns, day, day)
                kind = "sku_ads_gap" if attempt else "sku_ads"
                active = reports.load_active_job(ch, account_id, kind, key)
                info = json.loads(active["payload"] or "{}") if active else {}
                signature = {
                    cid: [str(expected[cid][0]), list(expected[cid][1])] for cid in campaigns
                }
                if (
                    active
                    and active["status"] == "completed"
                    and info.get("expected") == signature
                    and (
                        not attempt
                        or info.get("job") == job_id()
                        or all(item["state"] != "gap" for item in info["coverage"].values())
                    )
                ):
                    coverage = info["coverage"]
                else:
                    uuid = (
                        active["job_uuid"]
                        if active and active["status"] in ("pending", "ready")
                        else None
                    )

                    def save(
                        status: str,
                        uuid: str,
                        kind: str = kind,
                        key: str = key,
                        day: date = day,
                        signature: dict[str, Any] = signature,
                        **extra: Any,
                    ) -> None:
                        reports.save_job_state(
                            ch,
                            account_id=account_id,
                            report_kind=kind,
                            period_key=key,
                            job_uuid=uuid,
                            status=status,
                            payload=json.dumps(
                                dict(
                                    day=day.isoformat(),
                                    groupBy="DATE",
                                    job=job_id(),
                                    expected=signature,
                                    **extra,
                                )
                            ),
                        )

                    if not uuid:
                        uuid = reports.request_sku_report(client, campaigns, day, day)
                        save("pending", uuid)
                        wait("report_pending")
                    status = (
                        {"state": "OK"}
                        if active and active["status"] == "ready"
                        else reports.check_sku_report_status(client, uuid)
                    )
                    state = str(status.get("state", "")).upper()
                    if state in reports.TERMINAL_FAILURE_STATES or state == "EXPIRED":
                        save("failed", uuid, reason=state)
                        reasons.add("report_failed")
                        break
                    if state != "OK":
                        wait("report_pending")
                    if not active or active["status"] != "ready":
                        save("ready", uuid)
                    data = reports.download_sku_report(client, uuid)
                    coverage, values = reconcile(
                        day, {cid: expected[cid] for cid in campaigns}, data, account_id, run_id
                    )
                    lock.ensure_held()
                    count = _publish(ch, account_id, day, run_id, values, coverage, columns)
                    if count:
                        rebuild(day)
                    inserted += count
                    save("completed", uuid, coverage=coverage)
                done += sum(v["state"] == "complete" for v in coverage.values())
                reasons.update(
                    v["state"] for v in coverage.values() if v["state"] not in ("complete", "gap")
                )
                campaigns = [cid for cid in campaigns if coverage[cid]["state"] == "gap"]
                if not campaigns:
                    break
                if attempt:
                    reasons.add("sku_gap")
    if not total:
        reasons.add("no_daily_spend")
    return {
        "status": "partial" if reasons else "success",
        "rows": inserted,
        "completed_units": done,
        "total_units": total,
        "reason": ",".join(sorted(reasons)),
    }
