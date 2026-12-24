"""Public Yandex Market SSR state & JSON-LD parser and polite client.

SSR ``<noframes data-apiary="patch">`` extraction, ``EMPTY_PRODUCT_SHELL``
distinction, SmartCaptcha detection, and Yandex Pay price separation adapted
from Vladimir-Human/ru-marketplace-mcp (MIT License).
"""

from __future__ import annotations

import contextlib
import html as _html
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from enum import StrEnum
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode

import httpx

from collectors.competitor.coercion import coerce_price
from collectors.competitor.errors import (
    CompetitorErrorCode,
    CompetitorFetchError,
    classify_http_error,
)
from collectors.competitor.pacing import PolitePacer

_PATCH_OPEN = '<noframes data-apiary="patch">'
_PATCH_CLOSE = "</noframes>"
_CAPTCHA_MARKERS = (
    "smartcaptcha",
    "/showcaptcha",
    "checkbox_captcha",
    "verify you are human",
)
_EMPTY_RESULT_MARKER = "попробуйте сформулировать запрос"


class YmParseStatus(StrEnum):
    """Explicit outcome of parsing a Yandex Market HTML page."""

    OK = "ok"
    OK_ZONE = "ok_zone"
    OK_LDJSON_ONLY = "ok_ldjson_only"
    NO_PRODUCTS_FOUND = "no_products_found"
    CAPTCHA = "captcha"
    EMPTY_PRODUCT_SHELL = "empty_product_shell"
    EMPTY = "empty"


_ZONE_NAME_ATTR_RE = re.compile(r'\bdata-zone-name="productSnippet"')
_ZONE_DATA_ATTR_RE = re.compile(r'\bdata-zone-data="([^"]*)"')


def _iter_zone_snippets(html: str) -> Iterator[dict[str, Any]]:
    """Extract JSON payloads from ``data-zone-name="productSnippet"`` tags."""
    for match in _ZONE_NAME_ATTR_RE.finditer(html):
        start = html.rfind("<", 0, match.start())
        end = html.find(">", match.end())
        if start < 0 or end < 0:
            continue
        tag = html[start : end + 1]
        data_match = _ZONE_DATA_ATTR_RE.search(tag)
        if not data_match:
            continue
        raw = _html.unescape(data_match.group(1))
        with contextlib.suppress(TypeError, ValueError):
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                yield parsed


def _parse_zone_snippets(
    html: str,
    run_id: str,
    *,
    query: str,
    page: int,
    source_tier: str,
    now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Yandex Market SERP ``data-zone-data`` snippets (reference OK_ZONE tier)."""
    products_out: list[dict[str, Any]] = []
    prices_out: list[dict[str, Any]] = []
    positions_out: list[dict[str, Any]] = []
    seen: set[int] = set()

    for payload in _iter_zone_snippets(html):
        raw_id = str(
            payload.get("oskuId") or payload.get("marketSku") or payload.get("modelId") or ""
        )
        if not raw_id.isdigit():
            continue
        pid = int(raw_id)
        if pid in seen:
            continue
        seen.add(pid)

        base_price = coerce_price(payload.get("price"))
        everyday: float | None = None
        pay_price: float | None = None
        add_prices = payload.get("additionalPrices")
        if isinstance(add_prices, list):
            for ap in add_prices:
                if not isinstance(ap, dict):
                    continue
                kind = str(ap.get("type") or "")
                val = coerce_price(ap.get("price") or ap.get("value"))
                if kind == "withDiscount" and val is not None:
                    everyday = val
                elif kind in ("yaBank", "yandexPay", "plus") and val is not None:
                    pay_price = val
        elif isinstance(add_prices, dict):
            everyday = coerce_price(add_prices.get("withDiscount"))
            pay_price = coerce_price(add_prices.get("yaBank"))

        regular = everyday or base_price
        old_price = base_price if (everyday and base_price and base_price > everyday) else None
        if pay_price is not None and regular is not None and pay_price >= regular:
            pay_price = None

        raw_shop = payload.get("shop")
        shop_name = (
            str(raw_shop.get("name") or "")
            if isinstance(raw_shop, dict)
            else str(payload.get("shopName") or "")
        )
        raw_rating = payload.get("rating")
        if isinstance(raw_rating, dict):
            rating_val = float(raw_rating.get("value") or raw_rating.get("ratingValue") or 0.0)
            review_cnt = int(
                raw_rating.get("count")
                or raw_rating.get("ratingCount")
                or payload.get("reviewsCount")
                or 0
            )
        else:
            rating_val = (
                float(raw_rating or 0.0) if isinstance(raw_rating, (int, float, str)) else 0.0
            )
            raw_rev = payload.get("reviewsCount") or 0
            review_cnt = (
                int(raw_rev)
                if isinstance(raw_rev, (int, float, str)) and str(raw_rev).isdigit()
                else 0
            )

        raw_rating = payload.get("rating")
        if isinstance(raw_rating, dict):
            rating_val = float(raw_rating.get("value") or raw_rating.get("ratingValue") or 0.0)
            review_cnt = int(
                raw_rating.get("count")
                or raw_rating.get("ratingCount")
                or payload.get("reviewsCount")
                or 0
            )
        else:
            rating_val = (
                float(raw_rating or 0.0) if isinstance(raw_rating, (int, float, str)) else 0.0
            )
            raw_rev = payload.get("reviewsCount") or 0
            review_cnt = (
                int(raw_rev)
                if isinstance(raw_rev, (int, float, str)) and str(raw_rev).isdigit()
                else 0
            )

        encoded = json.dumps(payload, ensure_ascii=False)
        products_out.append(
            {
                "run_id": run_id,
                "marketplace": "ym",
                "product_id": pid,
                "name": str(payload.get("title") or ""),
                "brand": str(payload.get("vendor") or ""),
                "category_id": 0,
                "category_name": "",
                "supplier_id": int(payload["shopId"])
                if str(payload.get("shopId") or "").isdigit()
                else 0,
                "supplier_name": shop_name,
                "rating": round(rating_val, 2),
                "review_count": review_cnt,
                "payload": encoded,
                "updated_at": now,
            }
        )
        if regular is not None or pay_price is not None:
            sale_pct = 0
            if regular and old_price and old_price > regular:
                sale_pct = max(0, min(99, round((1.0 - regular / old_price) * 100)))
            prices_out.append(
                {
                    "run_id": run_id,
                    "marketplace": "ym",
                    "product_id": pid,
                    "price_rub": regular if regular is not None else 0.0,
                    "price_wallet_rub": pay_price,
                    "price_wallet_kind": "yandex_pay" if pay_price is not None else "",
                    "price_old_rub": old_price if old_price is not None else 0.0,
                    "sale_percent": sale_pct,
                    "in_stock": 1 if regular is not None else 0,
                    "source_tier": source_tier,
                    "snapshot_ts": now,
                    "payload": encoded,
                }
            )
        if query:
            positions_out.append(
                {
                    "run_id": run_id,
                    "marketplace": "ym",
                    "query": query,
                    "search_page": page,
                    "position": len(products_out),
                    "product_id": pid,
                    "price_rub": regular if regular is not None else 0.0,
                    "snapshot_ts": now,
                    "ingested_at": now,
                }
            )

    return products_out, prices_out, positions_out


class _JsonLd(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.active = False
        self.buffer = ""
        self.documents: list[Any] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self.active, self.buffer = True, ""

    def handle_data(self, data: str) -> None:
        if self.active:
            self.buffer += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.active:
            self.active = False
            with contextlib.suppress(TypeError, ValueError):
                self.documents.append(json.loads(self.buffer))


def _iter_patch_blocks(html: str) -> Iterator[dict[str, Any]]:
    """Yield decoded JSON dicts from ``<noframes data-apiary="patch">`` blocks."""
    cursor = 0
    open_len = len(_PATCH_OPEN)
    close_len = len(_PATCH_CLOSE)
    while True:
        start = html.find(_PATCH_OPEN, cursor)
        if start < 0:
            return
        body_start = start + open_len
        end = html.find(_PATCH_CLOSE, body_start)
        if end < 0:
            return
        raw = html[body_start:end].strip()
        cursor = end + close_len
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except TypeError, ValueError:
            continue
        if isinstance(parsed, dict):
            yield parsed


def _merge_collection_dict(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Merge entity collections without letting empty values clobber populated ones."""
    for entity_id, entity_data in incoming.items():
        if not isinstance(entity_data, dict):
            continue
        existing = target.get(entity_id)
        if not isinstance(existing, dict):
            target[entity_id] = dict(entity_data)
            continue
        for key, val in entity_data.items():
            if val is None or val == "" or val == [] or val == {}:
                if key not in existing:
                    existing[key] = val
            else:
                existing[key] = val


def _extract_ssr_collections(html: str) -> tuple[dict[str, dict[str, Any]], bool]:
    """Scan all apiary patch blocks and merge entity collections.

    Returns ``(collections, is_product_page_frame)``.
    """
    collections: dict[str, dict[str, Any]] = {
        "offer": {},
        "product": {},
        "shop": {},
        "vendor": {},
        "productSnippet": {},
    }
    is_product_frame = False

    def _walk(node: Any) -> None:
        nonlocal is_product_frame
        if isinstance(node, dict):
            if node.get("pageId") == "market:product":
                is_product_frame = True
            col = node.get("collections")
            if isinstance(col, dict):
                for cname in collections:
                    sub = col.get(cname)
                    if isinstance(sub, dict):
                        _merge_collection_dict(collections[cname], sub)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    _walk(value)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk(item)

    for patch in _iter_patch_blocks(html):
        _walk(patch)

    return collections, is_product_frame


def _products_from_ldjson(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [p for item in value for p in _products_from_ldjson(item)]
    if not isinstance(value, dict):
        return []
    if value.get("@type") == "Product":
        return [value]
    return [
        p
        for key in ("@graph", "itemListElement", "item")
        for p in _products_from_ldjson(value.get(key))
    ]


def _extract_ym_offer_prices(
    offer: dict[str, Any],
) -> tuple[float | None, float | None, float | None]:
    """Extract (regular_price, yandex_pay_price, old_price) from a YM SSR offer."""
    raw_prices = offer.get("prices")
    prices_obj: dict[str, Any] = raw_prices if isinstance(raw_prices, dict) else {}
    regular = coerce_price(prices_obj.get("value") or prices_obj.get("price") or offer.get("price"))
    raw_discount = prices_obj.get("discount")
    old = coerce_price(
        raw_discount.get("oldMin")
        if isinstance(raw_discount, dict)
        else prices_obj.get("oldPrice") or offer.get("oldPrice")
    )
    if old is not None and regular is not None and old <= regular:
        old = None

    pay_obj = offer.get("greenPrice") or offer.get("yandexPayPrice") or prices_obj.get("greenPrice")
    pay_price: float | None = None
    if isinstance(pay_obj, dict):
        pay_price = coerce_price(pay_obj.get("price") or pay_obj.get("value"))
    else:
        pay_price = coerce_price(pay_obj or offer.get("priceWithPlus"))

    if pay_price is not None and regular is not None and pay_price >= regular:
        pay_price = None

    return regular, pay_price, old


def _parse_ssr_collections(
    collections: dict[str, dict[str, Any]],
    run_id: str,
    *,
    query: str,
    page: int,
    source_tier: str,
    now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    products_out: list[dict[str, Any]] = []
    prices_out: list[dict[str, Any]] = []
    positions_out: list[dict[str, Any]] = []
    seen: set[int] = set()

    offers = collections["offer"]
    products_map = collections["product"]
    shops_map = collections["shop"]
    vendors_map = collections["vendor"]

    # Map productId -> best offer
    offer_by_product: dict[str, dict[str, Any]] = {}
    for offer in offers.values():
        pid_key = str(offer.get("productId") or offer.get("marketSku") or offer.get("skuId") or "")
        if pid_key and pid_key not in offer_by_product:
            offer_by_product[pid_key] = offer

    candidates: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for offer in offers.values():
        raw_sku = str(offer.get("marketSku") or offer.get("skuId") or offer.get("productId") or "")
        if not raw_sku.isdigit():
            continue
        pid = int(raw_sku)
        if pid in seen:
            continue
        seen.add(pid)
        prod = products_map.get(str(offer.get("productId") or raw_sku)) or {}
        candidates.append((pid, prod, offer))

    for pid_str, prod in products_map.items():
        raw_id = str(prod.get("marketSku") or prod.get("skuId") or prod.get("id") or pid_str)
        if not raw_id.isdigit():
            continue
        pid = int(raw_id)
        if pid in seen:
            continue
        seen.add(pid)
        offer = offer_by_product.get(pid_str) or offer_by_product.get(raw_id) or {}
        candidates.append((pid, prod, offer))

    for pid, prod, offer in candidates:
        title = str(
            prod.get("titles", {}).get("raw")
            if isinstance(prod.get("titles"), dict)
            else prod.get("title") or offer.get("titles", {}).get("raw")
            if isinstance(offer.get("titles"), dict)
            else offer.get("title") or ""
        ).strip()
        vendor_id = str(prod.get("vendorId") or offer.get("vendorId") or "")
        vendor = vendors_map.get(vendor_id) or {}
        brand = str(vendor.get("name") or prod.get("brand") or "").strip()

        shop_id_str = str(offer.get("shopId") or "")
        shop = shops_map.get(shop_id_str) or {}
        supplier_id = int(shop_id_str) if shop_id_str.isdigit() else 0
        supplier_name = str(shop.get("name") or offer.get("shopName") or "").strip()

        rating_val = float(
            prod.get("rating")
            or (prod.get("opinions", {}) or {}).get("rating")
            or offer.get("rating")
            or 0.0
        )
        review_count = int(
            prod.get("opinionsCount")
            or (prod.get("opinions", {}) or {}).get("count")
            or offer.get("reviewsCount")
            or 0
        )

        regular, pay_price, old_price = _extract_ym_offer_prices(offer)
        in_stock = 1 if (regular is not None and offer.get("isAvailable", True)) else 0
        payload = json.dumps({"product": prod, "offer": offer}, ensure_ascii=False)

        products_out.append(
            {
                "run_id": run_id,
                "marketplace": "ym",
                "product_id": pid,
                "name": title,
                "brand": brand,
                "category_id": int(prod.get("hid") or 0)
                if str(prod.get("hid") or "").isdigit()
                else 0,
                "category_name": str(prod.get("categoryName") or ""),
                "supplier_id": supplier_id,
                "supplier_name": supplier_name,
                "rating": rating_val,
                "review_count": review_count,
                "payload": payload,
                "updated_at": now,
            }
        )

        if regular is not None or pay_price is not None:
            sale_percent = 0
            if regular and old_price and old_price > regular:
                sale_percent = max(0, min(99, round((1.0 - regular / old_price) * 100)))
            prices_out.append(
                {
                    "run_id": run_id,
                    "marketplace": "ym",
                    "product_id": pid,
                    "price_rub": regular if regular is not None else 0.0,
                    "price_wallet_rub": pay_price,
                    "price_wallet_kind": "yandex_pay" if pay_price is not None else "",
                    "price_old_rub": old_price if old_price is not None else 0.0,
                    "sale_percent": sale_percent,
                    "in_stock": in_stock,
                    "source_tier": source_tier,
                    "snapshot_ts": now,
                    "payload": payload,
                }
            )

        if query:
            positions_out.append(
                {
                    "run_id": run_id,
                    "marketplace": "ym",
                    "query": query,
                    "search_page": page,
                    "position": len(products_out),
                    "product_id": pid,
                    "price_rub": regular if regular is not None else 0.0,
                    "snapshot_ts": now,
                    "ingested_at": now,
                }
            )

    return products_out, prices_out, positions_out


def parse_ym_page_with_status(
    html: str,
    run_id: str,
    *,
    query: str = "",
    page: int = 1,
    source_tier: str = "public_http",
) -> tuple[YmParseStatus, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Yandex Market HTML via SSR apiary patches with JSON-LD fallback.

    Distinguishes CAPTCHA, EMPTY_PRODUCT_SHELL, NO_PRODUCTS_FOUND, and PARSER_DRIFT.
    """
    lowered = html.lower()
    if any(marker in lowered for marker in _CAPTCHA_MARKERS):
        raise CompetitorFetchError(
            CompetitorErrorCode.CHALLENGE_REQUIRED,
            "Yandex Market returned SmartCaptcha / CAPTCHA challenge",
            marketplace="ym",
            degraded_reason="smartcaptcha",
        )

    now = datetime.now(UTC)
    collections, is_product_frame = _extract_ssr_collections(html)
    products, prices, positions = _parse_ssr_collections(
        collections,
        run_id,
        query=query,
        page=page,
        source_tier=source_tier,
        now=now,
    )
    if products:
        return YmParseStatus.OK, products, prices, positions

    # Second tier: data-zone-data productSnippet attributes (live YM SERP fallback)
    z_products, z_prices, z_positions = _parse_zone_snippets(
        html,
        run_id,
        query=query,
        page=page,
        source_tier=source_tier,
        now=now,
    )
    if z_products:
        return YmParseStatus.OK_ZONE, z_products, z_prices, z_positions

    # Third tier: JSON-LD when SSR patches and zone snippets are absent
    parser = _JsonLd()
    parser.feed(html)
    seen: set[int] = set()
    for item in _products_from_ldjson(parser.documents):
        sku = str(item.get("sku") or "")
        if not sku.isdigit() or int(sku) in seen:
            continue
        pid = int(sku)
        seen.add(pid)
        offer = item.get("offers") or {}
        if isinstance(offer, list):
            offer = offer[0] if offer else {}
        price = coerce_price(offer.get("price") or offer.get("lowPrice"))
        rating = item.get("aggregateRating") or {}
        brand = item.get("brand") or {}
        payload = json.dumps(item, ensure_ascii=False)
        products.append(
            {
                "run_id": run_id,
                "marketplace": "ym",
                "product_id": pid,
                "name": str(item.get("name") or ""),
                "brand": str(brand.get("name", "") if isinstance(brand, dict) else brand),
                "category_id": 0,
                "category_name": str(item.get("category") or ""),
                "supplier_id": 0,
                "supplier_name": "",
                "rating": float(rating.get("ratingValue") or 0),
                "review_count": int(rating.get("reviewCount") or 0),
                "payload": payload,
                "updated_at": now,
            }
        )
        if price is not None:
            prices.append(
                {
                    "run_id": run_id,
                    "marketplace": "ym",
                    "product_id": pid,
                    "price_rub": price,
                    "price_wallet_rub": None,
                    "price_wallet_kind": "",
                    "price_old_rub": 0.0,
                    "sale_percent": 0,
                    "in_stock": int(str(offer.get("availability", "")).endswith("InStock")),
                    "source_tier": source_tier,
                    "snapshot_ts": now,
                    "payload": payload,
                }
            )
        if query:
            positions.append(
                {
                    "run_id": run_id,
                    "marketplace": "ym",
                    "query": query,
                    "search_page": page,
                    "position": len(products),
                    "product_id": pid,
                    "price_rub": price if price is not None else 0.0,
                    "snapshot_ts": now,
                    "ingested_at": now,
                }
            )

    if products:
        return YmParseStatus.OK_LDJSON_ONLY, products, prices, positions

    if is_product_frame:
        raise CompetitorFetchError(
            CompetitorErrorCode.EMPTY_PRODUCT_SHELL,
            "Yandex Market served an empty product shell (degraded serving, not parser drift)",
            marketplace="ym",
            degraded_reason="empty_product_shell",
        )

    if _EMPTY_RESULT_MARKER in lowered:
        return YmParseStatus.NO_PRODUCTS_FOUND, [], [], []

    raise CompetitorFetchError(
        CompetitorErrorCode.PARSER_DRIFT,
        "Market page has no identifiable SSR or JSON-LD products (CAPTCHA or changed markup)",
        marketplace="ym",
    )


def parse_ym_page(
    html: str,
    run_id: str,
    *,
    query: str = "",
    page: int = 1,
    source_tier: str = "public_http",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Yandex Market page (backward-compatible 3-tuple return)."""
    _, products, prices, positions = parse_ym_page_with_status(
        html,
        run_id,
        query=query,
        page=page,
        source_tier=source_tier,
    )
    return products, prices, positions


class YmPublicClient:
    """Polite public HTTP client for Yandex Market storefront pages."""

    source_tier: str = "public_http"

    def __init__(self, *, pacer: PolitePacer | None = None) -> None:
        self._pacer = pacer or PolitePacer(marketplace="ym")

    @property
    def pacer(self) -> PolitePacer:
        return self._pacer

    def page(self, *, sku: str = "", query: str = "", page: int = 1) -> str:
        self._pacer.before_request()
        params = {"text": query, "page": str(page)} if query else {"sku": sku}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9",
            "Referer": "https://market.yandex.ru/",
            "Upgrade-Insecure-Requests": "1",
        }
        try:
            response = httpx.get(
                "https://market.yandex.ru/search?" + urlencode(params),
                headers=headers,
                timeout=30,
                follow_redirects=True,
            )
            response.raise_for_status()
            return response.text
        except httpx.HTTPStatusError as exc:
            err = classify_http_error(
                marketplace="ym",
                status_code=exc.response.status_code,
                body_preview=exc.response.text[:300],
            )
            self._pacer.record_error(err)
            raise err from exc
        except httpx.TimeoutException as exc:
            raise CompetitorFetchError(
                CompetitorErrorCode.TIMEOUT,
                f"YM request timed out: {exc}",
                marketplace="ym",
            ) from exc
        except Exception as exc:
            err = CompetitorFetchError(
                CompetitorErrorCode.TRANSPORT_DOWN,
                f"YM transport error: {exc}",
                marketplace="ym",
            )
            self._pacer.record_error(err)
            raise err from exc
