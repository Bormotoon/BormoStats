"""Periodic background sync for active BormoBridge v1 connections."""

from __future__ import annotations

from typing import Any

import structlog
from app.utils.celery_helpers import shared_task
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context

from common.query_cache import bump_generation

LOGGER = structlog.get_logger(__name__)


@shared_task(name="tasks.bridge.sync_bormosklad_bridge")
def sync_bormosklad_bridge() -> dict[str, Any]:
    """Sync active BormoSklad bridges (pull COGS/OPEX, push FBO stocks, bump cache)."""
    from app.core.config import get_settings
    from app.services.bridge_service import BridgeService

    run_id, started_at = new_run_context()
    ch = get_ch_client()
    settings = get_settings()
    total_synced = 0

    try:
        conns = list(
            ch.query(
                "SELECT organization_id FROM sys_bridge_connection FINAL"
                " WHERE peer_product = 'bormosklad' AND status = 'active'"
            ).named_results()
        )
        for conn in conns:
            org_id = str(conn["organization_id"])
            summary = BridgeService(ch, settings, org_id).sync_now()
            total_synced += summary.cogs_synced + summary.opex_synced + summary.fbo_stocks_pushed
        if total_synced > 0:
            bump_generation(get_redis_client())
        log_task_run(
            ch,
            "tasks.bridge.sync_bormosklad_bridge",
            run_id,
            started_at,
            "success",
            total_synced,
            f"Synced {len(conns)} active bridge(s)",
        )
        return {"status": "success", "connections": len(conns), "items": total_synced}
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
