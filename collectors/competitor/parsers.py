"""Parsers for WB public API responses.

Price extraction, basket routing, and mojibake recovery adapted from
Vladimir-Human/ru-marketplace-mcp (MIT License).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from collectors.competitor.coercion import kopecks_to_rub
from collectors.competitor.errors import CompetitorErrorCode, CompetitorFetchError

# Inclusive upper vol bound (nm_id // 100000) per WB MediaBasket CDN host.
_BASKET_UPPER_VOLS: tuple[tuple[int, str], ...] = (
    (143, "01"),
    (287, "02"),
    (431, "03"),
    (719, "04"),
    (1007, "05"),
    (1061, "06"),
    (1115, "07"),
    (1169, "08"),
    (1313, "09"),
    (1601, "10"),
    (1655, "11"),
    (1919, "12"),
    (2045, "13"),
    (2189, "14"),
    (2405, "15"),
    (2621, "16"),
    (2837, "17"),
    (3053, "18"),
    (3269, "19"),
    (3485, "20"),
    (3701, "21"),
    (3917, "22"),
    (4133, "23"),
    (4349, "24"),
    (4565, "25"),
    (4877, "26"),
    (5189, "27"),
    (5501, "28"),
    (5813, "29"),
    (6125, "30"),
    (6437, "31"),
    (6749, "32"),
    (7061, "33"),
    (7373, "34"),
    (7685, "35"),
    (7997, "36"),
    (8309, "37"),
    (8741, "38"),
    (9173, "39"),
    (9605, "40"),
    (10373, "41"),
    (11141, "42"),
    (11909, "43"),
    (12677, "44"),
    (13445, "45"),
    (14213, "46"),
    (14981, "47"),
    (15749, "48"),
    (16517, "49"),
    (17285, "50"),
    (18053, "51"),
    (18821, "52"),
    (19589, "53"),
    (20357, "54"),
    (21125, "55"),
    (21893, "56"),
    (22661, "57"),
    (23429, "58"),
    (24197, "59"),
    (24965, "60"),
    (25733, "61"),
    (26501, "62"),
    (27269, "63"),
    (28037, "64"),
    (28805, "65"),
)


def basket_for_sku(nm_id: int, *, fallback_basket: str = "basket-66") -> str:
    """Return WB MediaBasket CDN host for an nm_id."""
    vol = nm_id // 100000
    for upper, nn in _BASKET_UPPER_VOLS:
        if vol <= upper:
            return f"basket-{nn}.wbbasket.ru"
    return f"{fallback_basket}.wbbasket.ru"


def decode_mojibake(value: object) -> str:
    """Fix WB double-encoded UTF-8 best-effort; always returns a str."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        fixed = value.encode("latin-1").decode("utf-8")
        cyr_orig = sum("\u0400" <= ch <= "\u04ff" for ch in value)
        cyr_fixed = sum("\u0400" <= ch <= "\u04ff" for ch in fixed)
        return fixed if cyr_fixed > cyr_orig else value
    except UnicodeDecodeError, UnicodeEncodeError:
        return value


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


def _extract_size_stock(size: dict[str, Any]) -> int:
    stocks = size.get("stocks")
    if isinstance(stocks, list):
        return sum(_safe_int(s.get("qty")) for s in stocks if isinstance(s, dict))
    return _safe_int(size.get("qty") or size.get("quantity") or 0)


def extract_wb_prices(
    size: dict[str, Any],
    item: dict[str, Any] | None = None,
) -> tuple[float | None, float | None, float | None]:
    """Extract (regular_price_rub, wallet_price_rub, old_price_rub) from a WB size/item.

    WB API v2/v4 returns prices in kopecks under ``size["price"]``:
      - ``basic``: crossed-out original price
      - ``product``: regular customer price (without WB Wallet)
      - ``total`` / ``wallet``: conditional WB Wallet price when lower than ``product``
    """
    price_obj = size.get("price")
    regular: float | None = None
    wallet: float | None = None
    old: float | None = None

    if isinstance(price_obj, dict):
        basic_rub = kopecks_to_rub(price_obj.get("basic"))
        product_rub = kopecks_to_rub(price_obj.get("product"))
        total_rub = kopecks_to_rub(price_obj.get("total"))
        wallet_raw = kopecks_to_rub(price_obj.get("wallet"))

        regular = product_rub or total_rub
        if wallet_raw is not None and (regular is None or wallet_raw < regular):
            wallet = wallet_raw
        elif total_rub is not None and product_rub is not None and total_rub < product_rub:
            wallet = total_rub

        if basic_rub is not None and (regular is None or basic_rub > regular):
            old = basic_rub
    else:
        # Legacy flat fields in kopecks
        regular = kopecks_to_rub(
            size.get("totalPrice")
            or size.get("price")
            or (item.get("salePriceU") if isinstance(item, dict) else None)
        )
        wallet_raw = kopecks_to_rub(size.get("walletPrice"))
        if wallet_raw is not None and (regular is None or wallet_raw < regular):
            wallet = wallet_raw
        orig_rub = kopecks_to_rub(
            size.get("origPrice")
            or size.get("originalPrice")
            or (item.get("priceU") if isinstance(item, dict) else None)
        )
        if orig_rub is not None and (regular is None or orig_rub > regular):
            old = orig_rub

    return regular, wallet, old


def parse_wb_product_cards(
    records: list[dict[str, Any]],
    run_id: str,
    *,
    source_tier: str = "public_http",
    strict_integrity: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse WB card detail API response into product info and price rows.

    Returns (product_rows, price_rows).
    """
    now = datetime.now(UTC)
    product_rows: list[dict[str, Any]] = []
    price_rows: list[dict[str, Any]] = []

    for item in records:
        if not isinstance(item, dict):
            continue
        product_id = _safe_int(item.get("id"))
        if not product_id:
            continue

        name = decode_mojibake(item.get("name"))
        brand = decode_mojibake(item.get("brand"))
        category_id = _safe_int(item.get("subjectId") or item.get("subject_id"))
        category_name = decode_mojibake(item.get("subject") or item.get("subject_name"))
        supplier_id = _safe_int(item.get("supplierId") or item.get("supplier_id"))
        supplier_name = decode_mojibake(
            item.get("supplier") or item.get("supplierName") or item.get("supplier_name")
        )
        rating = _safe_float(item.get("reviewRating") or item.get("rating") or 0.0)
        review_count = _safe_int(item.get("feedbacks") or item.get("reviews"))

        product_rows.append(
            {
                "run_id": run_id,
                "marketplace": "wb",
                "product_id": product_id,
                "name": name,
                "brand": brand,
                "category_id": category_id,
                "category_name": category_name,
                "supplier_id": supplier_id,
                "supplier_name": supplier_name,
                "rating": rating,
                "review_count": review_count,
                "payload": json.dumps(item, ensure_ascii=True),
                "updated_at": now,
            }
        )

        sizes = item.get("sizes")
        if not isinstance(sizes, list):
            continue

        has_positive_stock = False
        has_valid_price = False
        for size in sizes:
            if not isinstance(size, dict):
                continue
            regular, wallet, old = extract_wb_prices(size, item)
            stock = _extract_size_stock(size)
            if stock > 0:
                has_positive_stock = True
            if regular is not None:
                has_valid_price = True

            sale = _safe_int(size.get("sale") or item.get("sale") or 0)
            if sale == 0 and regular and old and old > regular:
                sale = max(0, min(99, round((1.0 - regular / old) * 100)))

            if regular is None and wallet is None:
                continue

            price_rows.append(
                {
                    "run_id": run_id,
                    "marketplace": "wb",
                    "product_id": product_id,
                    "price_rub": regular if regular is not None else 0.0,
                    "price_wallet_rub": wallet,
                    "price_wallet_kind": "wb_wallet" if wallet is not None else "",
                    "price_old_rub": old if old is not None else 0.0,
                    "sale_percent": sale,
                    "in_stock": stock,
                    "source_tier": source_tier,
                    "snapshot_ts": now,
                    "payload": json.dumps(size, ensure_ascii=True),
                }
            )

        if strict_integrity and has_positive_stock and not has_valid_price:
            raise CompetitorFetchError(
                CompetitorErrorCode.PARSER_DRIFT,
                f"WB product {product_id} has positive stock without a sellable price",
                marketplace="wb",
                degraded_reason="positive_stock_without_price",
            )

    return product_rows, price_rows


def parse_wb_search_results(
    records: list[dict[str, Any]],
    run_id: str,
    query: str,
    search_page: int,
) -> list[dict[str, Any]]:
    """Parse WB search API response into search result rows.

    Returns search_rows for raw_competitor_search.
    """
    now = datetime.now(UTC)
    rows: list[dict[str, Any]] = []

    for position, item in enumerate(records, start=1):
        if not isinstance(item, dict):
            continue
        product_id = _safe_int(item.get("id"))
        if not product_id:
            continue

        regular: float | None = None
        sizes = item.get("sizes")
        if isinstance(sizes, list) and sizes and isinstance(sizes[0], dict):
            regular, _, _ = extract_wb_prices(sizes[0], item)
        if regular is None:
            regular = kopecks_to_rub(
                item.get("salePriceU") or item.get("priceU") or item.get("totalPrice")
            )

        rows.append(
            {
                "run_id": run_id,
                "marketplace": "wb",
                "query": query,
                "search_page": search_page,
                "position": position,
                "product_id": product_id,
                "price_rub": regular if regular is not None else 0.0,
                "snapshot_ts": now,
                "ingested_at": now,
            }
        )

    return rows
