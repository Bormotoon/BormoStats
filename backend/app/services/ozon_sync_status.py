"""Public Ozon status fields. The job store is local; never poll Seller or Performance here."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

LOGGER = structlog.get_logger(__name__)

LABELS = {
    "queued": "В очереди",
    "running": "Загружается",
    "waiting_quota": "Ожидание лимита Ozon",
    "waiting_report": "Ожидаем отчёт Ozon",
    "partial": "Данные загружены частично",
    "completed": "Завершено",
    "failed": "Требуется проверка",
    "not_run": "Нет данных о запуске",
    "rate_limited": "Ожидание лимита Ozon",
}


REASONS = {
    "sku_gap": "Часть расходов без детализации по SKU",
    "unsupported": "Кампания не поддерживает детализацию по SKU",
    "amount_conflict": "Расходы по SKU расходятся с итогом кампании",
    "dimension_conflict": "Различаются валюта или вид расходов",
    "no_daily_spend": "Нет подтверждённых дневных расходов",
    "report_failed": "Ozon не сформировал отчёт",
    "redis_unavailable": "Управление лимитами временно недоступно",
    "paused": "Запросы приостановлены",
    "fallback": "Общий остаток FBO получен резервным способом",
    "rebuild_pending": "Ожидаем пересчёт витрин",
    "http_429": "Ozon ограничил частоту запросов",
    "http_500": "Ошибка сервера Ozon",
}


def read_jobs(org: str, accounts: list[str], selected: str | None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for aid in accounts:
        if selected and selected != aid:
            continue
        try:
            from common.ozon_jobs import status_for

            result[aid] = status_for(org, aid)
        except Exception:
            LOGGER.warning("ozon_job_status_unavailable")
            result[aid] = {"_unavailable": True}
    return result


def _epoch(value: Any) -> float:
    if not value:
        return 0
    try:
        dt = datetime.fromisoformat(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("Europe/Moscow"))
        return dt.timestamp()
    except ValueError:
        return 0


def enrich(ds: dict[str, Any], jobs: dict[str, Any]) -> None:
    key = ds["dataset"]
    job = jobs.get(key) or {}
    active = job.get("status") in {"queued", "running", "waiting_quota", "waiting_report"}
    if (
        not active
        and job.get("updated_at")
        and _epoch(job["updated_at"]) < _epoch(ds.get("started_at"))
    ):
        job = {}
    ds.update(
        {
            k: job.get(k)
            for k in (
                "job_id",
                "reason_code",
                "completed_units",
                "total_units",
                "unit_type",
                "data_as_of",
                "coverage",
                "source",
                "fallback",
            )
        }
    )
    if key == "stocks":
        from common.ozon_policy import lookup

        policy = lookup("seller", "POST", "/v1/analytics/stocks")
        if policy is None:
            return
        interval = policy.interval_ms // 1000
        ds["ozon_quota"] = {
            "interval_seconds": interval,
            "next_attempt_at": job.get("next_attempt_at"),
        }
    else:
        ds["ozon_quota"] = {"interval_seconds": None, "next_attempt_at": job.get("next_attempt_at")}
    ds["source"] = ds["source"] or "ozon"
    ds["next_attempt_at"] = job.get("next_attempt_at") or ds.get("next_retry_at")
    ds["last_attempt_at"] = (
        job.get("last_attempt_at") or job.get("updated_at") or ds.get("started_at")
    )
    if _epoch(job.get("last_success_at")) > _epoch(ds.get("last_success_at")):
        ds["last_success_at"] = job["last_success_at"]
    status = job.get("status") or ds["status"]
    if status == "success":
        status = "completed"
    reason = ds["reason_code"]
    ds["reason_label"] = " · ".join(
        REASONS[k] for k in str(reason or "").split(",") if k in REASONS
    )
    ds.pop("reason", None)
    if jobs.get("_unavailable"):
        ds["reason_label"] = "Журнал заданий временно недоступен"
    if status not in LABELS or jobs.get("_unavailable"):
        status = "failed"
    if reason in {"worker_unavailable", "no_consumer", "consumer_unavailable"}:
        status, label = "failed", "Обработчик Ozon недоступен"
    elif key == "stocks" and (
        ds["fallback"] or reason in {"fallback", "fallback_v4", "fbo_fallback"}
    ):
        status, label = "partial", "Разбивка по складам уточняется"
    else:
        label = LABELS[status]
    # Match the other marketplaces while stripping credentials and internal URLs.
    from collectors.common.redaction import sanitize_error_message

    message = sanitize_error_message(str(ds.get("error_message") or ""), max_len=400)
    if message.lower() in {"secret", "password", "token"}:
        message = ""
    if status in {"failed", "partial"} and message:
        ds["reason_label"] = " · ".join(filter(None, (ds["reason_label"], message)))
    ds.update(status=status, status_label=label, error_message="")
    if job:
        if active or (not ds.get("run_id") and not ds.get("finished_at")):
            ds["rows_ingested"] = job.get("rows_ingested")
        elif job.get("rows_ingested") is not None:
            ds["rows_ingested"] = job["rows_ingested"]
