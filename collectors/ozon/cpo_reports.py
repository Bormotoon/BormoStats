"""Official Ozon Performance CPO selected/all orders reports, separate from CPC."""

from __future__ import annotations

import json
import time
from datetime import date
from typing import Any

from common.ozon_cpo import parse_cpo_orders
from common.ozon_jobs import Defer, job_id, managed

from .sku_ad_reports import (
    TERMINAL_FAILURE_STATES,
    _validate_report_uuid,
    cache_key,
    check_sku_report_status,
    download_sku_report,
    load_active_job,
    save_job_state,
)


def fetch_cpo_report(
    client: Any,
    scope: str,
    start: date,
    stop: date,
    *,
    ch: Any,
    account_id: str,
    timeout: float = 180.0,
) -> dict[str, Any]:
    if scope not in {"selected", "all"} or not 0 <= (stop - start).days < 31:
        raise ValueError("Invalid CPO report window/scope")
    kind = f"cpo_{scope}"
    key = cache_key(account_id, [kind], start, stop)
    active = load_active_job(ch, account_id, kind, key)
    uuid = str(active["job_uuid"]) if active and active.get("job_uuid") else ""
    # Completed days are refreshed rather than reusing an old generated file forever.
    if active and active.get("status") == "completed":
        cached = json.loads(active.get("payload") or "{}")
        if (
            job_id()
            and cached.get("managed_job") == job_id()
            and isinstance(cached.get("report"), dict)
        ):
            parse_cpo_orders(cached["report"], scope, start, stop)
            return dict(cached["report"])
        uuid = ""
    if not uuid:
        d1 = f"{start.isoformat()}T00:00:00+03:00"
        d2 = f"{stop.isoformat()}T23:59:59+03:00"
        if scope == "selected":
            job = client.http.post(
                "/api/client/statistic/orders/generate/json",
                headers={
                    "Authorization": "Bearer " + client._access_token(),
                    "Accept": "application/json",
                },
                json={"from": d1, "to": d2},
            )
        else:
            job = client._get(
                "/api/client/statistics/all_sku_promo/orders/generate/json",
                {"timeBounds.from": d1, "timeBounds.to": d2},
            )
        uuid = str(job.get("UUID") or "") if isinstance(job, dict) else ""
        uuid = _validate_report_uuid(uuid)
        save_job_state(
            ch,
            account_id=account_id,
            report_kind=kind,
            period_key=key,
            job_uuid=uuid,
            status="pending",
        )
    uuid = _validate_report_uuid(uuid)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = check_sku_report_status(client, uuid)
        state = str(status.get("state") or "").upper()
        if state == "OK":
            data = download_sku_report(client, uuid)
            try:
                parse_cpo_orders(data, scope, start, stop)
            except ValueError:
                save_job_state(
                    ch,
                    account_id=account_id,
                    report_kind=kind,
                    period_key=key,
                    job_uuid=uuid,
                    status="failed",
                    error="invalid CPO report",
                )
                raise
            save_job_state(
                ch,
                account_id=account_id,
                report_kind=kind,
                period_key=key,
                job_uuid=uuid,
                status="completed",
                payload=json.dumps({"managed_job": job_id(), "report": data}, ensure_ascii=False)
                if job_id()
                else "",
            )
            return data
        if state in TERMINAL_FAILURE_STATES:
            save_job_state(
                ch,
                account_id=account_id,
                report_kind=kind,
                period_key=key,
                job_uuid=uuid,
                status="failed",
                error=state,
            )
            raise RuntimeError(f"Ozon CPO report failed: {state}")
        if managed():
            raise Defer(5, "waiting_report")
        time.sleep(4)
    raise TimeoutError("Ozon CPO orders report pending")
