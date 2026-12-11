"""Periodic background sync for active BormoBridge v1 connections."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import app as _app_pkg
import structlog
from app.utils.celery_helpers import shared_task
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context

from common.query_cache import bump_generation

LOGGER = structlog.get_logger(__name__)


def _ensure_backend_importable() -> None:
    """Ensure PEP 420 namespace package ``app`` also resolves ``backend/app`` modules."""
    backend_app = str(Path(__file__).resolve().parents[3] / "backend" / "app")
    if Path(backend_app).is_dir() and backend_app not in _app_pkg.__path__:
        _app_pkg.__path__.append(backend_app)


@shared_task(name="tasks.bridge.sync_bormosklad_bridge")
def sync_bormosklad_bridge() -> dict[str, Any]:
    """Sync active BormoSklad bridges (pull COGS/OPEX, push FBO stocks, rebuild repricer mart)."""
    _ensure_backend_importable()
    from app.core.config import get_settings
    from app.services.bridge_service import BridgeService
    from app.tasks.marts import _build_price_current

    run_id, started_at = new_run_context()
    ch = get_ch_client()
    settings = get_settings()
    total_synced = 0
    total_cogs_synced = 0

    try:
        conns = list(
            ch.query(
                "SELECT organization_id FROM sys_bridge_connection FINAL"
                " WHERE peer_product = 'bormosklad' AND status = 'active'"
            ).named_results()
        )
        failed_orgs: list[str] = []
        for conn in conns:
            org_id = str(conn["organization_id"])
            try:
                summary = BridgeService(ch, settings, org_id).sync_now()
                total_cogs_synced += summary.cogs_synced
                total_synced += (
                    summary.cogs_synced + summary.opex_synced + summary.fbo_stocks_pushed
                )
                if summary.error:
                    failed_orgs.append(f"{org_id}: {summary.error}")
            except Exception as org_exc:
                LOGGER.exception(
                    "bridge_org_sync_failed", organization_id=org_id, error=str(org_exc)
                )
                failed_orgs.append(f"{org_id}: {org_exc}")
        if total_cogs_synced > 0:
            try:
                _build_price_current(ch)
            except Exception as mart_exc:
                LOGGER.warning("bridge_price_mart_refresh_failed", error=str(mart_exc))
        if total_synced > 0:
            bump_generation(get_redis_client())
        status_label = "partial" if failed_orgs else "success"
        note = f"Synced {len(conns) - len(failed_orgs)}/{len(conns)} active bridge(s)"
        if failed_orgs:
            note += f"; errors: {'; '.join(failed_orgs)[:400]}"
        log_task_run(
            ch,
            "tasks.bridge.sync_bormosklad_bridge",
            run_id,
            started_at,
            status_label,
            total_synced,
            note,
        )
        return {
            "status": status_label,
            "connections": len(conns),
            "failed": len(failed_orgs),
            "items": total_synced,
        }
    except Exception as exc:
        LOGGER.exception("bridge_periodic_sync_failed", error=str(exc))
        log_task_run(
            ch,
            "tasks.bridge.sync_bormosklad_bridge",
            run_id,
            started_at,
            "failed",
            total_synced,
            str(exc),
        )
        raise


@shared_task(name="tasks.bridge.push_closed_realizations")
def push_closed_realizations() -> dict[str, Any]:
    """Push yesterday's closed realization reports to active BormoSklad peers (idempotent)."""
    _ensure_backend_importable()
    from app.core.config import get_settings
    from app.models.bridge import BridgeRealizationPushRequest
    from app.services.bridge_service import BridgeService, _parse_sync_options

    run_id, started_at = new_run_context()
    ch = get_ch_client()
    settings = get_settings()
    target_day = (datetime.now(UTC) - timedelta(days=1)).date()
    pushed = 0
    failed = 0

    try:
        conns = list(
            ch.query(
                "SELECT organization_id, sync_options_json FROM sys_bridge_connection FINAL"
                " WHERE peer_product = 'bormosklad' AND status = 'active'"
            ).named_results()
        )
        for conn in conns:
            opts = _parse_sync_options(conn.get("sync_options_json"))
            if not opts.sync_realization:
                continue
            org_id = str(conn["organization_id"])
            svc = BridgeService(ch, settings, org_id)
            accounts = list(
                ch.query(
                    "SELECT DISTINCT marketplace, account_id FROM dim_account FINAL"
                    " WHERE organization_id = {oid:String}"
                    " AND marketplace IN ('wb', 'ozon', 'ym')",
                    parameters={"oid": org_id},
                ).named_results()
            )
            for acc in accounts:
                mp = str(acc["marketplace"])
                aid = str(acc["account_id"])
                try:
                    svc.push_realization_to_sklad(
                        BridgeRealizationPushRequest(
                            marketplace=mp,  # type: ignore[arg-type]
                            account_id=aid,
                            date_from=target_day,
                            date_to=target_day,
                            period_key=f"daily-{target_day.isoformat()}",
                        )
                    )
                    pushed += 1
                except Exception as exc:
                    failed += 1
                    LOGGER.warning(
                        "bridge_realization_push_failed",
                        organization_id=org_id,
                        marketplace=mp,
                        account_id=aid,
                        error=str(exc),
                    )
        status_label = "partial" if failed and pushed else ("failed" if failed else "success")
        log_task_run(
            ch,
            "tasks.bridge.push_closed_realizations",
            run_id,
            started_at,
            status_label,
            pushed,
            f"Pushed {pushed} realization(s) for {target_day.isoformat()} (failed={failed})",
        )
        return {"status": status_label, "pushed": pushed, "failed": failed}
    except Exception as exc:
        LOGGER.exception("bridge_realization_task_failed", error=str(exc))
        log_task_run(
            ch,
            "tasks.bridge.push_closed_realizations",
            run_id,
            started_at,
            "failed",
            pushed,
            str(exc),
        )
        raise
