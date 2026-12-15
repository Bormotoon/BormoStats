"""Buyers' reviews: collect them from WB and Ozon and auto-reply to the ones without text.

Every run stores the unanswered reviews and the recently answered ones, records the outcome
per account in ``sys_review_sync`` and then, for organizations that turned auto replies on,
answers unanswered reviews without text by the mode set for their rating (a random template
or an AI draft). Reviews with text are never answered automatically: they wait for a person
on the reviews page.
"""

from __future__ import annotations

import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import structlog
from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.locking import LockNotAcquiredError, lock_scope
from app.utils.marketplace_actions import actions_enabled
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context

from collectors.common.http_client import CircuitOpenError
from collectors.reviews import (
    REVIEW_COLUMNS,
    OzonReviewsClient,
    WbFeedbacksClient,
    YmReviewsClient,
    describe_error,
    parse_ozon_review,
    parse_wb_feedback,
    parse_ym_feedback,
    send_reply,
)
from common.review_store import (
    STATUS_FAILED,
    STATUS_SENT,
    auto_reply_text,
    load_settings,
    load_templates,
    record_reply,
)
from common.reviews import RATINGS, AiReplyClient

LOGGER = structlog.get_logger(__name__)
TASK_NAME = "tasks.reviews.sync_reviews"
WB_ACCOUNT_ID = os.getenv("WB_ACCOUNT_ID", "default")
OZON_ACCOUNT_ID = os.getenv("OZON_ACCOUNT_ID", "default")
# answered reviews are kept for the page's history this far back
ANSWERED_LOOKBACK_DAYS = 90
OZON_PROCESSED_PAGES = 10
# reviews older than this are not auto-answered: the buyer has long moved on
AUTO_REPLY_MAX_AGE_DAYS = 30
# a reply that failed is retried after this long, not on every run
FAILED_RETRY_HOURS = 6
DEFAULT_AUTO_REPLIES_PER_RUN = 100

STATUS_OK = "ok"
STATUS_UNAVAILABLE = "unavailable"
STATUS_ERROR = "error"
STATUS_NO_CREDENTIALS = "no_credentials"


def wb_feedbacks_token() -> str:
    """A token with the "Вопросы и отзывы" category; WB content tokens often carry it."""
    return (
        credentials.value("WB_TOKEN_FEEDBACKS").strip()
        or credentials.value("WB_TOKEN_CONTENT").strip()
    )


def auto_replies_per_run() -> int:
    try:
        return max(1, int(os.getenv("REVIEW_AUTO_REPLIES_PER_RUN", "")))
    except ValueError:
        return DEFAULT_AUTO_REPLIES_PER_RUN


def _insert_reviews(ch: Any, rows: list[dict[str, Any]]) -> None:
    if rows:
        ch.insert(
            "fct_review",
            [[r[c] for c in REVIEW_COLUMNS] for r in rows],
            column_names=REVIEW_COLUMNS,
        )


def _record_sync(
    ch: Any, marketplace: str, account_id: str, status: str, message: str, unanswered: int
) -> None:
    ch.insert(
        "sys_review_sync",
        [
            [
                marketplace,
                account_id,
                status,
                message[:1000],
                unanswered,
                datetime.now(UTC).replace(microsecond=0),
            ]
        ],
        column_names=["marketplace", "account_id", "status", "message", "unanswered", "synced_at"],
    )


def _sync_status(exc: Exception) -> str:
    """403/401/404 mean the method is not available to this key or subscription."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {401, 403, 404}:
        return STATUS_UNAVAILABLE
    return STATUS_ERROR


def collect_wb(ch: Any, account_id: str, now: datetime) -> tuple[str, str, int]:
    token = wb_feedbacks_token()
    if not token:
        return STATUS_NO_CREDENTIALS, "нет токена WB_TOKEN_FEEDBACKS (или WB_TOKEN_CONTENT)", 0
    with WbFeedbacksClient(token) as wb:
        unanswered = [
            parse_wb_feedback(i, account_id=account_id, synced_at=now)
            for i in wb.feedbacks(is_answered=False)
        ]
        _insert_reviews(ch, unanswered)
        answered = [
            parse_wb_feedback(i, account_id=account_id, synced_at=now)
            for i in wb.feedbacks(
                is_answered=True, date_from=now - timedelta(days=ANSWERED_LOOKBACK_DAYS)
            )
        ]
        _insert_reviews(ch, answered)
    return (
        STATUS_OK,
        f"неотвеченных {len(unanswered)},"
        f" отвеченных за {ANSWERED_LOOKBACK_DAYS} дней {len(answered)}",
        len(unanswered),
    )


def _fill_ozon_names(ch: Any, account_id: str, rows: list[dict[str, Any]]) -> None:
    """Ozon reviews name the SKU only: the article and the name come from the catalogue."""
    skus = sorted({r["product_id"] for r in rows if r["product_id"]})
    if not skus:
        return
    found = ch.query(
        "SELECT product_id, anyLast(offer_id), anyLast(title) FROM dim_product FINAL"
        " WHERE marketplace = 'ozon' AND account_id = {aid:String}"
        " AND product_id IN {skus:Array(String)} GROUP BY product_id",
        parameters={"aid": account_id, "skus": skus},
    ).result_rows
    names = {str(sku): (offer or "", title or "") for sku, offer, title in found}
    for row in rows:
        offer, title = names.get(row["product_id"], ("", ""))
        row["offer_id"], row["product_name"] = offer, title


def _fill_ym_names(ch: Any, account_id: str, rows: list[dict[str, Any]]) -> None:
    """Enrich YM feedbacks with missing article or title from dim_product."""
    ids = sorted(
        {
            val
            for r in rows
            for val in (str(r.get("product_id") or ""), str(r.get("offer_id") or ""))
            if val
        }
    )
    if not ids or not hasattr(ch, "query"):
        return
    ym_accounts = list(credentials.account_ids("ym")) if credentials.campaign_ids("ym") else []
    aids = list(dict.fromkeys([*ym_accounts, account_id]))
    try:
        if len(aids) == 1:
            found = ch.query(
                "SELECT product_id, anyLast(offer_id), anyLast(title) FROM dim_product FINAL"
                " WHERE marketplace = 'ym' AND account_id = {aid:String}"
                " AND (product_id IN {ids:Array(String)} OR offer_id IN {ids:Array(String)})"
                " GROUP BY product_id",
                parameters={"aid": aids[0], "ids": ids},
            ).result_rows
        else:
            found = ch.query(
                "SELECT product_id, anyLast(offer_id), anyLast(title) FROM dim_product FINAL"
                " WHERE marketplace = 'ym' AND account_id IN {aids:Array(String)}"
                " AND (product_id IN {ids:Array(String)} OR offer_id IN {ids:Array(String)})"
                " GROUP BY product_id",
                parameters={"aids": aids, "ids": ids},
            ).result_rows
    except Exception:
        return
    by_product = {str(pid): (str(offer or ""), str(title or "")) for pid, offer, title in found}
    by_offer = {str(offer): (str(pid), str(title or "")) for pid, offer, title in found if offer}
    for row in rows:
        pid = str(row.get("product_id") or "")
        offer = str(row.get("offer_id") or "")
        if pid in by_product:
            cat_offer, cat_title = by_product[pid]
            if not offer and cat_offer:
                row["offer_id"] = cat_offer
            if not row.get("product_name") and cat_title:
                row["product_name"] = cat_title
        elif offer in by_offer:
            cat_pid, cat_title = by_offer[offer]
            if (not pid or pid == offer) and cat_pid:
                row["product_id"] = cat_pid
            if not row.get("product_name") and cat_title:
                row["product_name"] = cat_title


def collect_ym(ch: Any, account_id: str, now: datetime) -> tuple[str, str, int]:
    key = credentials.value("YM_API_KEY_REVIEWS") or credentials.value("YM_API_KEY")
    business = credentials.value("YM_BUSINESS_ID")
    if not key or not business:
        return STATUS_NO_CREDENTIALS, "нет YM_API_KEY или YM_BUSINESS_ID", 0
    with YmReviewsClient(key, business) as client:
        rows = [
            parse_ym_feedback(i, account_id=account_id, synced_at=now) for i in client.feedbacks()
        ]
    _fill_ym_names(ch, account_id, rows)
    _insert_reviews(ch, rows)
    unanswered = sum(not row["is_answered"] for row in rows)
    return STATUS_OK, f"загружено {len(rows)}, неотвеченных {unanswered}", unanswered


def collect_ozon(ch: Any, account_id: str, now: datetime) -> tuple[str, str, int]:
    client_id = credentials.value("OZON_CLIENT_ID").strip()
    api_key = credentials.value("OZON_API_KEY").strip()
    if not client_id or not api_key:
        return STATUS_NO_CREDENTIALS, "нет ключа Ozon Seller API", 0
    with OzonReviewsClient(client_id, api_key) as ozon:
        unanswered = [
            parse_ozon_review(i, account_id=account_id, synced_at=now)
            for i in ozon.reviews(status="UNPROCESSED")
        ]
        processed = [
            parse_ozon_review(i, account_id=account_id, synced_at=now)
            for i in ozon.reviews(status="PROCESSED", max_pages=OZON_PROCESSED_PAGES)
        ]
    rows = unanswered + processed
    _fill_ozon_names(ch, account_id, rows)
    _insert_reviews(ch, rows)
    return (
        STATUS_OK,
        f"необработанных {len(unanswered)}, обработанных {len(processed)}",
        len(unanswered),
    )


def _account_orgs(ch: Any) -> dict[tuple[str, str], str]:
    rows = ch.query(
        "SELECT marketplace, account_id, organization_id FROM dim_account FINAL"
    ).result_rows
    return {(str(m), str(a)): str(o) for m, a, o in rows}


def pending_auto_reviews(
    ch: Any, organization_id: str, limit: int, *, include_with_text: bool = False
) -> list[dict[str, Any]]:
    """Unanswered reviews of the organization that no reply was sent to yet."""
    text_filter = "" if include_with_text else " AND r.has_text = 0"
    result = ch.query(
        "SELECT r.marketplace AS marketplace, r.account_id AS account_id, r.review_id AS review_id,"
        " r.rating AS rating, r.text AS text, r.pros AS pros, r.cons AS cons,"
        " r.has_text AS has_text, r.user_name AS user_name, r.product_name AS product_name"
        " FROM fct_review AS r FINAL"
        f" WHERE r.is_answered = 0{text_filter} AND r.rating BETWEEN 1 AND 5"
        " AND r.created_at >= now() - INTERVAL {age:UInt32} DAY"
        " AND (r.marketplace, r.account_id) IN ("
        "   SELECT marketplace, account_id FROM dim_account FINAL"
        "   WHERE organization_id = {oid:String})"
        " AND (r.marketplace, r.account_id, r.review_id) NOT IN ("
        "   SELECT marketplace, account_id, review_id FROM sys_review_reply"
        "   WHERE status = {sent:String}"
        "   OR (status = {failed:String} AND created_at >= now() - INTERVAL {retry:UInt32} HOUR))"
        " ORDER BY r.created_at LIMIT {lim:UInt32}",
        parameters={
            "oid": organization_id,
            "age": AUTO_REPLY_MAX_AGE_DAYS,
            "sent": STATUS_SENT,
            "failed": STATUS_FAILED,
            "retry": FAILED_RETRY_HOURS,
            "lim": limit,
        },
    )
    return list(result.named_results())


def auto_reply(ch: Any, organization_id: str, budget: int, stats: Counter[str]) -> int:
    if not _auto_reply_actions_enabled():
        stats["auto_blocked_actions_disabled"] += 1
        return 0
    settings = load_settings(ch, organization_id)
    has_active_no_text = any(settings.mode_for(r, has_text=False) != "off" for r in RATINGS)
    has_active_text = settings.auto_with_text_enabled and any(
        settings.mode_for(r, has_text=True) != "off" for r in RATINGS
    )
    if not settings.auto_enabled or not (has_active_no_text or has_active_text):
        return 0
    templates = load_templates(ch, organization_id)
    sent = 0
    with AiReplyClient.from_env(prefer_llama_cpp=settings.llama_cpp_enabled) as ai:
        for review in pending_auto_reviews(
            ch, organization_id, budget, include_with_text=settings.auto_with_text_enabled
        ):
            if not credentials.permits(
                review["marketplace"], review["account_id"], organization_id
            ):
                stats["marketplace_account_mismatch"] += 1
                continue
            has_text = bool(review.get("has_text"))
            mode = settings.mode_for(int(review["rating"]), has_text=has_text)
            if mode == "off":
                continue
            text, source = auto_reply_text(review, mode, templates, ai)
            if not text:
                stats["auto_no_text"] += 1
                continue
            error = send_reply(
                review["marketplace"],
                review["review_id"],
                text,
                wb_token=wb_feedbacks_token(),
                ozon_client_id=credentials.value("OZON_CLIENT_ID"),
                ozon_api_key=credentials.value("OZON_API_KEY"),
                ym_api_key=credentials.value("YM_API_KEY_REVIEWS")
                or credentials.value("YM_API_KEY"),
                ym_business_id=credentials.value("YM_BUSINESS_ID"),
            )
            record_reply(
                ch,
                organization_id=organization_id,
                marketplace=review["marketplace"],
                account_id=review["account_id"],
                review_id=review["review_id"],
                text=text,
                source=source,
                error=error,
                created_by="auto",
            )
            stats["auto_failed" if error else "auto_sent"] += 1
            if not error:
                sent += 1
    return sent


def _auto_reply_actions_enabled() -> bool:
    """Use REVIEW_AUTO_REPLY_ACTIONS_ENABLED if set, else MARKETPLACE_ACTIONS_ENABLED."""
    raw = os.getenv("REVIEW_AUTO_REPLY_ACTIONS_ENABLED")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return actions_enabled()


@shared_task(name=TASK_NAME)
@credentials.marketplace_task()
def sync_reviews() -> dict[str, object]:
    """Collect reviews of every marketplace and send the auto replies that are due."""
    run_id, started_at = new_run_context()
    ch = get_ch_client()
    stats: Counter[str] = Counter()
    now = datetime.now(UTC).replace(microsecond=0)
    try:
        with lock_scope(get_redis_client(), source="reviews", account_id="all", ttl_seconds=1800):
            for marketplace, account_id, collect in (
                ("wb", credentials.account_id("wb", WB_ACCOUNT_ID), collect_wb),
                ("ozon", credentials.account_id("ozon", OZON_ACCOUNT_ID), collect_ozon),
                (
                    "ym",
                    credentials.primary_account_id("ym"),
                    collect_ym,
                ),
            ):
                if not credentials.permits(marketplace, account_id):
                    continue
                try:
                    status, message, unanswered = collect(ch, account_id, now)
                except (httpx.HTTPError, CircuitOpenError) as exc:
                    status, message, unanswered = _sync_status(exc), describe_error(exc), 0
                    LOGGER.warning("reviews_collect_failed", marketplace=marketplace, error=message)
                _record_sync(ch, marketplace, account_id, status, message, unanswered)
                stats[f"{marketplace}_{status}"] += 1
                stats[f"{marketplace}_unanswered"] = unanswered

            budget = auto_replies_per_run()
            for organization_id in sorted(set(_account_orgs(ch).values())):
                if budget <= 0:
                    break
                budget -= auto_reply(ch, organization_id, budget, stats)
    except LockNotAcquiredError:
        LOGGER.warning("reviews_skipped_lock_held")
        return {"run_id": run_id, "status": "skipped"}
    except Exception as exc:
        log_task_run(ch, TASK_NAME, run_id, started_at, "failed", 0, str(exc), meta=dict(stats))
        raise
    log_task_run(
        ch,
        TASK_NAME,
        run_id,
        started_at,
        "success",
        stats["auto_sent"],
        "reviews synced",
        meta=dict(stats),
    )
    LOGGER.info("reviews_sync_complete", **stats)
    return {"run_id": run_id, "status": "success", **stats}
