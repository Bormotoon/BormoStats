"""Parser for Ozon public composer API responses and reviews.

Widget normalization, Ozon Card vs regular price separation, and review pool
de-mixing (requested_item_id vs pool_variants, zero author PII) adapted from
Vladimir-Human/ru-marketplace-mcp (MIT License).
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from collectors.competitor.coercion import coerce_price


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except TypeError, ValueError:
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return float(value)
    except TypeError, ValueError:
        return default


def _safe_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    try:
        return str(value).strip()
    except TypeError, ValueError:
        return default


def _dig(data: dict[str, Any] | None, *keys: str) -> Any:
    """Deep dictionary key lookup."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _extract_seller(sellers: list[dict[str, Any]]) -> tuple[int, str]:
    """Extract (supplier_id, supplier_name) from Ozon seller widget dicts without PII."""
    supplier_id = 0
    supplier_name = ""
    for seller in sellers:
        if not isinstance(seller, dict):
            continue
        if not supplier_id:
            raw_id = seller.get("sellerId") or seller.get("id")
            if isinstance(raw_id, int) and raw_id > 0:
                supplier_id = raw_id
            elif isinstance(raw_id, str) and raw_id.strip().isdigit():
                supplier_id = int(raw_id.strip())
        if not supplier_name:
            raw_name = seller.get("name") or seller.get("title")
            if isinstance(raw_name, str) and raw_name.strip():
                supplier_name = raw_name.strip()
    return supplier_id, supplier_name


def parse_ozon_product_cards(
    records: list[dict[str, Any]],
    run_id: str,
    *,
    source_tier: str = "public_http",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Ozon composer API responses into product info and price rows.

    Separates regular price (``price_rub``) and Ozon Card price
    (``price_wallet_rub``, ``price_wallet_kind='ozon_card'``).
    """
    now = datetime.now(UTC)
    product_rows: list[dict[str, Any]] = []
    price_rows: list[dict[str, Any]] = []

    for state in records:
        if not isinstance(state, dict):
            continue
        widget_state = _dig(state, "widgetStates")
        if not isinstance(widget_state, dict):
            continue

        product_id = _safe_int(state.get("_requested_product_id") or 0)
        name = ""
        brand = ""
        category_name = ""
        rating = 0.0
        review_count = 0
        price: float | None = None
        card_price: float | None = None
        price_old: float | None = None
        stock = 0
        is_available: bool | None = None
        websale_price = False
        sellers: list[dict[str, Any]] = []

        for key, raw in widget_state.items():
            try:
                payload = json.loads(raw) if isinstance(raw, str) else raw
            except TypeError, ValueError:
                continue
            if not isinstance(payload, dict):
                continue

            if "webProductHeading" in key or "webStickyProducts" in key:
                if not name:
                    name = _safe_str(payload.get("title") or payload.get("name"))
                if not brand:
                    brand = _safe_str(payload.get("brandName") or payload.get("brand"))
                if not product_id:
                    product_id = _safe_int(payload.get("id"))
                seller = payload.get("seller")
                if isinstance(seller, dict) and seller:
                    sellers.append(seller)

            elif key.partition("-")[0] == "webCurrentSeller":
                cell = payload.get("sellerCell")
                if isinstance(cell, dict) and "sellerId" in cell:
                    sellers.append({k: cell[k] for k in ("sellerId", "name", "link") if k in cell})

            elif "webPrice" in key:
                if isinstance(payload.get("isAvailable"), bool):
                    is_available = payload["isAvailable"]
                    if is_available is False and websale_price:
                        price = None
                        price_old = None
                        websale_price = False
                if (price is None or websale_price) and (
                    payload.get("price") is not None or payload.get("cardPrice") is not None
                ):
                    p = coerce_price(payload.get("price"))
                    cp = coerce_price(payload.get("cardPrice"))
                    orig = coerce_price(payload.get("originalPrice"))
                    price = p
                    card_price = cp if (cp is not None and (p is None or cp < p)) else None
                    price_old = orig if (orig is not None and (p is None or orig > p)) else None
                    websale_price = False

            elif "webSale" in key:
                cti = payload.get("cellTrackingInfo")
                tracking = cti.get("product") if isinstance(cti, dict) else None
                if (
                    isinstance(tracking, dict)
                    and tracking
                    and price is None
                    and is_available is not False
                ):
                    final = tracking.get("finalPrice")
                    base = tracking.get("price")
                    cur = final if final is not None else base
                    if cur is not None:
                        p = coerce_price(cur)
                        orig = coerce_price(base)
                        price = p
                        price_old = orig if (orig is not None and (p is None or orig > p)) else None
                        websale_price = True
                        if not product_id:
                            product_id = _safe_int(tracking.get("id"))

            elif "webStock" in key:
                stock = _safe_int(payload.get("stock"))

            elif "webReviewProductScore" in key:
                rating = _safe_float(payload.get("totalScore"))
                review_count = _safe_int(payload.get("reviewsCount"))

            elif "webRating" in key and rating == 0.0:
                rating = _safe_float(payload.get("rating"))
                review_count = _safe_int(payload.get("reviewCount"))

            elif "webCategoryHeader" in key:
                cat = payload.get("category")
                category_name = _safe_str(cat.get("name") if isinstance(cat, dict) else None)

        if not product_id:
            continue

        supplier_id, supplier_name = _extract_seller(sellers)
        if stock == 0 and is_available is True:
            stock = 1

        product_rows.append(
            {
                "run_id": run_id,
                "marketplace": "ozon",
                "product_id": product_id,
                "name": name,
                "brand": brand,
                "category_id": 0,
                "category_name": category_name,
                "supplier_id": supplier_id,
                "supplier_name": supplier_name,
                "rating": rating,
                "review_count": review_count,
                "payload": json.dumps(state, ensure_ascii=True),
                "updated_at": now,
            }
        )

        if price is None and card_price is None:
            continue

        sale_percent = 0
        if price and price_old and price_old > price:
            sale_percent = max(0, min(99, round((1.0 - price / price_old) * 100)))

        price_rows.append(
            {
                "run_id": run_id,
                "marketplace": "ozon",
                "product_id": product_id,
                "price_rub": price if price is not None else 0.0,
                "price_wallet_rub": card_price,
                "price_wallet_kind": "ozon_card" if card_price is not None else "",
                "price_old_rub": price_old if price_old is not None else 0.0,
                "sale_percent": sale_percent,
                "in_stock": stock,
                "source_tier": source_tier,
                "snapshot_ts": now,
                "payload": json.dumps(
                    {
                        "price": price,
                        "card_price": card_price,
                        "price_old": price_old,
                        "stock": stock,
                    },
                    ensure_ascii=True,
                ),
            }
        )

    return product_rows, price_rows


def _coerce_review_item_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _ts_to_iso(value: Any) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return dt.datetime.fromtimestamp(float(value), tz=UTC).isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def parse_ozon_reviews(
    raw_reviews: list[dict[str, Any]],
    *,
    requested_item_id: int,
) -> dict[str, Any]:
    """Normalize Ozon reviews and separate requested SKU reviews from pooled variants.

    Never retains author names, avatars, or any buyer PII (152-FZ compliant).
    """
    normalized: list[dict[str, Any]] = []
    own_reviews: list[dict[str, Any]] = []
    pool_variants: Counter[int] = Counter()

    for rev in raw_reviews:
        if not isinstance(rev, dict):
            continue
        raw_content = rev.get("content")
        content: dict[str, Any] = raw_content if isinstance(raw_content, dict) else rev
        score = _safe_int(content.get("score") or rev.get("score") or rev.get("rating"))
        item_id = _coerce_review_item_id(rev.get("itemId") or rev.get("item_id") or rev.get("sku"))
        comment = _safe_str(content.get("comment") or rev.get("text"))
        positive = _safe_str(content.get("positive") or rev.get("pros"))
        negative = _safe_str(content.get("negative") or rev.get("cons"))
        created_at = _ts_to_iso(
            rev.get("publishedAt") or rev.get("createdAt") or rev.get("created_at")
        )

        entry = {
            "marketplace": "ozon",
            "item_id": item_id,
            "is_own_sku": item_id == requested_item_id if item_id is not None else None,
            "rating": score,
            "text": comment,
            "pros": positive,
            "cons": negative,
            "created_at": created_at,
        }
        normalized.append(entry)
        if item_id == requested_item_id:
            own_reviews.append(entry)
        elif item_id is not None:
            pool_variants[item_id] += 1

    return {
        "requested_item_id": requested_item_id,
        "total_reviews": len(normalized),
        "own_reviews_count": len(own_reviews),
        "own_reviews": own_reviews,
        "all_reviews": normalized,
        "pool_variants": dict(pool_variants),
    }
