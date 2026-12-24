"""Buyers' reviews: WB Feedbacks API and Ozon Review API (read and reply).

WB: https://feedbacks-api.wildberries.ru, a token with the "Вопросы и отзывы" category; every
method of the category shares 3 requests per second. Ozon: the Review API of the Seller API,
available to sellers with the Premium Plus subscription (403 otherwise).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from collectors.common.http_client import JsonHttpClient
from common.reviews import review_has_text

WB_FEEDBACKS_BASE_URL = "https://feedbacks-api.wildberries.ru"
WB_FEEDBACKS_PATH = "/api/v1/feedbacks"
WB_FEEDBACK_ANSWER_PATH = "/api/v1/feedbacks/answer"
WB_FEEDBACKS_PAGE = 5000
WB_FEEDBACKS_MAX_SKIP = 199_990
# 3 requests per second for the whole category
WB_FEEDBACKS_PAUSE_SECONDS = 0.35

OZON_BASE_URL = "https://api-seller.ozon.ru"
OZON_REVIEW_LIST_PATH = "/v1/review/list"
OZON_REVIEW_COMMENT_PATH = "/v1/review/comment/create"
OZON_REVIEW_COMMENT_LIST_PATH = "/v1/review/comment/list"
OZON_REVIEW_COMMENT_DELETE_PATH = "/v1/review/comment/delete"
OZON_REVIEW_PAGE = 100
OZON_REVIEW_MAX_PAGES = 200
YM_BASE_URL = "https://api.partner.market.yandex.ru"

WB_DELETE_UNSUPPORTED_REASON = (
    "Wildberries не позволяет удалять опубликованный ответ через API — можно только отредактировать"
)


def _ts(value: Any) -> datetime:
    """An ISO timestamp of the API as an aware UTC datetime (now when missing)."""
    if isinstance(value, str) and value:
        with suppress(ValueError):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)
    return datetime.now(UTC)


class WbFeedbacksClient:
    def __init__(self, token: str) -> None:
        self._token = token
        self._http = JsonHttpClient(WB_FEEDBACKS_BASE_URL, marketplace="wb")

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> WbFeedbacksClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": self._token}

    def feedbacks(
        self, *, is_answered: bool, date_from: datetime | None = None, max_items: int = 50_000
    ) -> Iterator[dict[str, Any]]:
        """Feedbacks, newest first, page by page; ``date_from`` bounds answered ones."""
        skip = 0
        returned = 0
        while skip <= WB_FEEDBACKS_MAX_SKIP and returned < max_items:
            params: dict[str, Any] = {
                "isAnswered": str(is_answered).lower(),
                "take": WB_FEEDBACKS_PAGE,
                "skip": skip,
                "order": "dateDesc",
            }
            if date_from is not None:
                params["dateFrom"] = int(date_from.timestamp())
            payload = self._http.get(WB_FEEDBACKS_PATH, headers=self._headers(), params=params)
            data = payload.get("data") if isinstance(payload, dict) else None
            items = [i for i in (data or {}).get("feedbacks") or [] if isinstance(i, dict)]
            yield from items
            returned += len(items)
            if len(items) < WB_FEEDBACKS_PAGE:
                return
            skip += WB_FEEDBACKS_PAGE
            time.sleep(WB_FEEDBACKS_PAUSE_SECONDS)

    def answer(self, feedback_id: str, text: str) -> None:
        self._http.post(
            WB_FEEDBACK_ANSWER_PATH, headers=self._headers(), json={"id": feedback_id, "text": text}
        )
        time.sleep(WB_FEEDBACKS_PAUSE_SECONDS)

    def edit_answer(self, feedback_id: str, text: str) -> None:
        self._http.patch(
            WB_FEEDBACK_ANSWER_PATH, headers=self._headers(), json={"id": feedback_id, "text": text}
        )
        time.sleep(WB_FEEDBACKS_PAUSE_SECONDS)


class OzonReviewsClient:
    def __init__(self, client_id: str, api_key: str) -> None:
        self._client_id = client_id
        self._api_key = api_key
        self._http = JsonHttpClient(OZON_BASE_URL, marketplace="ozon")

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> OzonReviewsClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {"Client-Id": self._client_id, "Api-Key": self._api_key}

    def reviews(
        self, *, status: str, max_pages: int = OZON_REVIEW_MAX_PAGES
    ) -> Iterator[dict[str, Any]]:
        """Reviews of a status (UNPROCESSED, PROCESSED or ALL), newest first."""
        last_id = ""
        for _ in range(max_pages):
            body: dict[str, Any] = {"limit": OZON_REVIEW_PAGE, "sort_dir": "DESC", "status": status}
            if last_id:
                body["last_id"] = last_id
            payload = self._http.post(OZON_REVIEW_LIST_PATH, headers=self._headers(), json=body)
            payload = payload if isinstance(payload, dict) else {}
            yield from (r for r in payload.get("reviews") or [] if isinstance(r, dict))
            last_id = str(payload.get("last_id") or "")
            if not payload.get("has_next") or not last_id:
                return

    def comment(self, review_id: str, text: str) -> None:
        self._http.post(
            OZON_REVIEW_COMMENT_PATH,
            headers=self._headers(),
            json={"review_id": review_id, "text": text, "mark_review_as_processed": True},
        )

    def list_comments(self, review_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        payload = self._http.post(
            OZON_REVIEW_COMMENT_LIST_PATH,
            headers=self._headers(),
            json={"review_id": review_id, "limit": limit, "sort_dir": "DESC"},
        )
        if not isinstance(payload, dict):
            return []
        return [c for c in payload.get("comments") or [] if isinstance(c, dict)]

    def latest_owner_comment_id(self, review_id: str) -> str:
        for item in self.list_comments(review_id):
            if item.get("is_owner") and item.get("id"):
                return str(item["id"])
        return ""

    def delete_comment(self, comment_id: str) -> None:
        self._http.post(
            OZON_REVIEW_COMMENT_DELETE_PATH,
            headers=self._headers(),
            json={"comment_id": comment_id},
        )

    def edit_comment(self, review_id: str, text: str) -> None:
        old_id = self.latest_owner_comment_id(review_id)
        if old_id:
            self.delete_comment(old_id)
        self.comment(review_id, text)


class YmReviewsClient:
    def __init__(self, api_key: str, business_id: str) -> None:
        self._api_key = api_key
        self._business_id = business_id
        self._http = JsonHttpClient(YM_BASE_URL, marketplace="ym")

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> YmReviewsClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {"Api-Key": self._api_key}

    def feedbacks(self, *, page_size: int = 200) -> Iterator[dict[str, Any]]:
        from collectors.ym.client import YmClient

        with YmClient(self._api_key) as client:
            yield from client.feedbacks(self._business_id, {}, page_size=page_size)

    def answer(self, feedback_id: str, text: str) -> None:
        self._http.post(
            f"/v2/businesses/{self._business_id}/goods-feedback/comments/update",
            headers=self._headers(),
            json={"feedbackId": int(feedback_id), "comment": {"text": text}},
        )

    def list_comments(self, feedback_id: str) -> list[dict[str, Any]]:
        payload = self._http.post(
            f"/v2/businesses/{self._business_id}/goods-feedback/comments",
            headers=self._headers(),
            json={"feedbackIds": [int(feedback_id)]},
        )
        if not isinstance(payload, dict):
            return []
        result = payload.get("result")
        if not isinstance(result, dict):
            return []
        raw = result.get("comments") or []
        return [c for c in raw if isinstance(c, dict)]

    def latest_shop_comment_id(self, feedback_id: str) -> int | None:
        for item in self.list_comments(feedback_id):
            author = item.get("author") or {}
            author_type = str(author.get("type") or "").upper() if isinstance(author, dict) else ""
            if author_type == "SHOP" and item.get("id") is not None:
                return int(item["id"])
        return None

    def edit_answer(self, feedback_id: str, text: str) -> None:
        comment_body: dict[str, Any] = {"text": text}
        comment_id = self.latest_shop_comment_id(feedback_id)
        if comment_id is not None:
            comment_body["id"] = comment_id
        self._http.post(
            f"/v2/businesses/{self._business_id}/goods-feedback/comments/update",
            headers=self._headers(),
            json={"feedbackId": int(feedback_id), "comment": comment_body},
        )

    def delete_answer(self, feedback_id: str) -> None:
        comment_id = self.latest_shop_comment_id(feedback_id)
        if comment_id is None:
            raise ValueError("Ответ магазина не найден в Яндекс Маркете")
        self._http.post(
            f"/v2/businesses/{self._business_id}/goods-feedback/comments/delete",
            headers=self._headers(),
            json={"id": comment_id},
        )


def parse_wb_feedback(
    item: dict[str, Any], *, account_id: str, synced_at: datetime
) -> dict[str, Any]:
    details = item.get("productDetails") or {}
    answer = item.get("answer") or {}
    text = str(item.get("text") or "")
    pros = str(item.get("pros") or "")
    cons = str(item.get("cons") or "")
    answer_text = str(answer.get("text") or "") if isinstance(answer, dict) else ""
    return {
        "marketplace": "wb",
        "account_id": account_id,
        "review_id": str(item.get("id") or ""),
        "product_id": str(details.get("nmId") or ""),
        "offer_id": str(details.get("supplierArticle") or ""),
        "product_name": str(details.get("productName") or ""),
        "rating": int(item.get("productValuation") or 0),
        "text": text,
        "pros": pros,
        "cons": cons,
        "has_text": 1 if review_has_text(text, pros, cons) else 0,
        "user_name": str(item.get("userName") or ""),
        "photos": len(item.get("photoLinks") or []),
        "created_at": _ts(item.get("createdDate")),
        "is_answered": 1 if answer_text else 0,
        "answer_text": answer_text,
        "payload": json.dumps(item, ensure_ascii=False)[:20_000],
        "synced_at": synced_at,
    }


def parse_ozon_review(
    item: dict[str, Any], *, account_id: str, synced_at: datetime
) -> dict[str, Any]:
    text = str(item.get("text") or "")
    return {
        "marketplace": "ozon",
        "account_id": account_id,
        "review_id": str(item.get("id") or ""),
        "product_id": str(item.get("sku") or ""),
        "offer_id": "",
        "product_name": "",
        "rating": int(item.get("rating") or 0),
        "text": text,
        "pros": "",
        "cons": "",
        "has_text": 1 if review_has_text(text) else 0,
        "user_name": "",
        "photos": int(item.get("photos_amount") or 0),
        "created_at": _ts(item.get("published_at")),
        # Ozon marks a review PROCESSED once it is answered (or marked by hand)
        "is_answered": 1
        if item.get("status") == "PROCESSED" or int(item.get("comments_amount") or 0) > 0
        else 0,
        "answer_text": "",
        "payload": json.dumps(item, ensure_ascii=False)[:20_000],
        "synced_at": synced_at,
    }


def parse_ym_feedback(
    item: dict[str, Any], *, account_id: str, synced_at: datetime
) -> dict[str, Any]:
    description = item.get("description") or {}
    statistics = item.get("statistics") or {}
    description = description if isinstance(description, dict) else {}
    statistics = statistics if isinstance(statistics, dict) else {}
    text = str(description.get("comment") or "")
    pros = str(description.get("advantages") or "")
    cons = str(description.get("disadvantages") or "")
    product = item.get("product") or {}
    product = product if isinstance(product, dict) else {}
    return {
        "marketplace": "ym",
        "account_id": account_id,
        "review_id": str(item.get("feedbackId") or ""),
        "product_id": str(product.get("marketSku") or item.get("marketSku") or ""),
        "offer_id": str(
            (item.get("identifiers") or {}).get("offerId")
            or product.get("offerId")
            or item.get("offerId")
            or ""
        ),
        "product_name": str(product.get("name") or ""),
        "rating": int(statistics.get("rating") or 0),
        "text": text,
        "pros": pros,
        "cons": cons,
        "has_text": 1 if review_has_text(text, pros, cons) else 0,
        "user_name": str(item.get("author") or ""),
        "photos": len(item.get("photos") or []),
        "created_at": _ts(item.get("createdAt")),
        "is_answered": 0 if item.get("needReaction") else 1,
        "answer_text": "",
        "payload": json.dumps(item, ensure_ascii=False)[:20_000],
        "synced_at": synced_at,
    }


REVIEW_COLUMNS = [
    "marketplace",
    "account_id",
    "review_id",
    "product_id",
    "offer_id",
    "product_name",
    "rating",
    "text",
    "pros",
    "cons",
    "has_text",
    "user_name",
    "photos",
    "created_at",
    "is_answered",
    "answer_text",
    "payload",
    "synced_at",
]


def send_reply(
    marketplace: str,
    review_id: str,
    text: str,
    *,
    wb_token: str = "",
    ozon_client_id: str = "",
    ozon_api_key: str = "",
    ym_api_key: str = "",
    ym_business_id: str = "",
) -> str:
    """Send one reply; returns "" on success or the error to show and keep."""
    try:
        if marketplace == "wb":
            if not wb_token:
                return "нет токена WB с категорией «Вопросы и отзывы» (WB_TOKEN_FEEDBACKS)"
            with WbFeedbacksClient(wb_token) as wb:
                wb.answer(review_id, text)
        elif marketplace == "ozon":
            if not (ozon_client_id and ozon_api_key):
                return "нет ключа Ozon Seller API (OZON_CLIENT_ID, OZON_API_KEY)"
            with OzonReviewsClient(ozon_client_id, ozon_api_key) as ozon:
                ozon.comment(review_id, text)
        elif marketplace == "ym":
            if not (ym_api_key and ym_business_id):
                return "нет ключа Yandex Market Partner API (YM_API_KEY, YM_BUSINESS_ID)"
            with YmReviewsClient(ym_api_key, ym_business_id) as ym:
                ym.answer(review_id, text)
        else:
            return f"площадка {marketplace} не поддерживается"
    except Exception as exc:
        return describe_error(exc)
    return ""


def edit_reply(
    marketplace: str,
    review_id: str,
    text: str,
    *,
    wb_token: str = "",
    ozon_client_id: str = "",
    ozon_api_key: str = "",
    ym_api_key: str = "",
    ym_business_id: str = "",
) -> str:
    """Edit an already-published reply; returns "" on success or error text."""
    try:
        if marketplace == "wb":
            if not wb_token:
                return "нет токена WB с категорией «Вопросы и отзывы» (WB_TOKEN_FEEDBACKS)"
            with WbFeedbacksClient(wb_token) as wb:
                wb.edit_answer(review_id, text)
        elif marketplace == "ozon":
            if not (ozon_client_id and ozon_api_key):
                return "нет ключа Ozon Seller API (OZON_CLIENT_ID, OZON_API_KEY)"
            with OzonReviewsClient(ozon_client_id, ozon_api_key) as ozon:
                ozon.edit_comment(review_id, text)
        elif marketplace == "ym":
            if not (ym_api_key and ym_business_id):
                return "нет ключа Yandex Market Partner API (YM_API_KEY, YM_BUSINESS_ID)"
            with YmReviewsClient(ym_api_key, ym_business_id) as ym:
                ym.edit_answer(review_id, text)
        else:
            return f"площадка {marketplace} не поддерживается"
    except Exception as exc:
        return describe_error(exc)
    return ""


def delete_reply(
    marketplace: str,
    review_id: str,
    *,
    ozon_client_id: str = "",
    ozon_api_key: str = "",
    ym_api_key: str = "",
    ym_business_id: str = "",
) -> str:
    """Delete a published reply on the marketplace; returns "" on success or error text."""
    try:
        if marketplace == "wb":
            return WB_DELETE_UNSUPPORTED_REASON
        if marketplace == "ozon":
            if not (ozon_client_id and ozon_api_key):
                return "нет ключа Ozon Seller API (OZON_CLIENT_ID, OZON_API_KEY)"
            with OzonReviewsClient(ozon_client_id, ozon_api_key) as ozon:
                comment_id = ozon.latest_owner_comment_id(review_id)
                if not comment_id:
                    return "Ответ продавца не найден на Ozon (возможно, уже удалён)"
                ozon.delete_comment(comment_id)
        elif marketplace == "ym":
            if not (ym_api_key and ym_business_id):
                return "нет ключа Yandex Market Partner API (YM_API_KEY, YM_BUSINESS_ID)"
            with YmReviewsClient(ym_api_key, ym_business_id) as ym:
                ym.delete_answer(review_id)
        else:
            return f"площадка {marketplace} не поддерживается"
    except Exception as exc:
        return describe_error(exc)
    return ""


def describe_error(exc: Exception) -> str:
    """An HTTP error as "HTTP 403: <body>", trimmed for storage and display."""
    response = getattr(exc, "response", None)
    if response is not None:
        return f"HTTP {response.status_code}: {response.text[:500]}"
    return f"{type(exc).__name__}: {exc}"[:500]
