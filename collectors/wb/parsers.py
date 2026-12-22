"""WB response parsers."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime
from typing import Any

from collectors.common.time import as_ch_datetime, parse_dt
from common.dates_msk import moscow_today, parse_wb_moscow_ts, to_moscow_date


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except TypeError, ValueError:
        return default


def _to_datetime(value: Any, default: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(UTC)
    if isinstance(value, str):
        parsed = parse_dt(value)
        if parsed:
            return parsed
    return default or datetime.now(UTC)


def _to_wb_moscow_datetime(value: Any, default: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        parsed = parse_wb_moscow_ts(value)
        if parsed:
            return parsed
    if isinstance(value, str):
        parsed = parse_wb_moscow_ts(value)
        if parsed:
            return parsed
    return default or datetime.now(UTC)


def parse_sales(
    records: list[dict[str, Any]], run_id: str, account_id: str
) -> list[dict[str, Any]]:
    """Parse ``/api/v1/supplier/sales`` rows: one row per sold (``S…``) or returned (``R…``) unit.

    ``price_rub`` is the seller's price after the seller's discount (``priceWithDisc``, the
    same basis as Ozon's ``seller_price``), always positive; ``payout_rub`` is ``forPay``,
    the amount due for the unit before logistics, negative for a return.
    """
    rows: list[dict[str, Any]] = []
    for item in records:
        last_change = _to_wb_moscow_datetime(item.get("lastChangeDate") or item.get("lastChangeDt"))
        event_ts = _to_wb_moscow_datetime(item.get("date"), default=last_change)
        # the method has no quantity field: every row is one unit
        quantity = _safe_int(item.get("quantity") or item.get("saleQty") or 1, 1)
        sale_id = str(item.get("saleID") or "")
        price = _safe_float(item.get("priceWithDisc") or item.get("totalPrice"))
        payout = _safe_float(item.get("forPay"))
        is_return = (
            1
            if sale_id.upper().startswith("R")
            or quantity < 0
            or price < 0
            or payout < 0
            or "возврат" in str(item.get("supplierOperName") or "").lower()
            else 0
        )
        rows.append(
            {
                "run_id": run_id,
                "account_id": account_id,
                "srid": str(item.get("srid") or item.get("saleID") or item.get("gNumber") or ""),
                "sale_id": sale_id,
                "last_change_ts": as_ch_datetime(last_change),
                "event_ts": as_ch_datetime(event_ts),
                "nm_id": _safe_int(item.get("nmId")),
                "chrt_id": _safe_int(item.get("chrtId")),
                "barcode": item.get("barcode"),
                "quantity": abs(quantity),
                "price_rub": abs(price),
                "payout_rub": -abs(payout) if is_return else payout,
                "is_return": is_return,
                "payload": json.dumps(item, ensure_ascii=True),
            }
        )
    return rows


def parse_orders(
    records: list[dict[str, Any]], run_id: str, account_id: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in records:
        last_change = _to_wb_moscow_datetime(item.get("lastChangeDate") or item.get("lastChangeDt"))
        event_ts = _to_wb_moscow_datetime(item.get("date"), default=last_change)
        rows.append(
            {
                "run_id": run_id,
                "account_id": account_id,
                "srid": str(item.get("srid") or item.get("odid") or item.get("gNumber") or ""),
                "last_change_ts": as_ch_datetime(last_change),
                "event_ts": as_ch_datetime(event_ts),
                "nm_id": _safe_int(item.get("nmId")),
                "chrt_id": _safe_int(item.get("chrtId")),
                "quantity": max(1, _safe_int(item.get("quantity"), 1)),
                # seller's price after the seller's discount, as for sales; totalPrice is
                # the list price before any discount
                "price_rub": _safe_float(
                    item.get("priceWithDisc") or item.get("totalPrice") or item.get("price")
                ),
                "payload": json.dumps(item, ensure_ascii=True),
            }
        )
    return rows


_WB_DELIVERY_TYPE_MODEL: dict[int, str] = {
    1: "FBS",
    2: "DBS",
    3: "DBW",
    5: "PICKUP",
    6: "EDBS",
}


def parse_warehouses(
    records: list[dict[str, Any]],
    run_id: str,
    account_id: str,
    snapshot_ts: datetime,
) -> list[dict[str, Any]]:
    """Parse ``GET /api/v3/warehouses`` seller warehouses directory."""
    snap = as_ch_datetime(snapshot_ts)
    rows: list[dict[str, Any]] = []
    for item in records:
        warehouse_id = _safe_int(item.get("id"))
        if warehouse_id <= 0:
            continue
        delivery_type = max(0, _safe_int(item.get("deliveryType")))
        rows.append(
            {
                "run_id": run_id,
                "account_id": account_id,
                "warehouse_id": warehouse_id,
                "office_id": _safe_int(item.get("officeId")),
                "name": str(item.get("name") or ""),
                "delivery_type": delivery_type,
                "fulfillment_model": _WB_DELIVERY_TYPE_MODEL.get(delivery_type, "FBS"),
                "is_deleting": 1 if item.get("isDeleting") else 0,
                "is_processing": 1 if item.get("isProcessing") else 0,
                "snapshot_ts": snap,
                "payload": json.dumps(item, ensure_ascii=True),
            }
        )
    return rows


def parse_stocks(
    records: list[dict[str, Any]],
    run_id: str,
    account_id: str,
    snapshot_ts: datetime,
) -> list[dict[str, Any]]:
    """Parse WB FBW (``wb-warehouses``) and seller warehouse (FBS/DBS/DBW) stocks.

    Keeps one row per ``(chrt_id, warehouse_id)`` so FBW and each seller warehouse stay
    separate without overwriting one another.
    """
    snap = as_ch_datetime(snapshot_ts)
    grouped: dict[tuple[int, int | None], dict[str, Any]] = {}
    for item in records:
        chrt_id = _safe_int(item.get("chrtId"))
        raw_wh = item.get("warehouseId")
        warehouse_id = _safe_int(raw_wh) if raw_wh is not None else None
        model = str(item.get("fulfillment_model") or item.get("_fulfillment_model") or "").upper()
        if not model:
            model = "FBW"
        key = (chrt_id, warehouse_id)
        row = grouped.get(key)
        if row is None:
            row = grouped[key] = {
                "run_id": run_id,
                "account_id": account_id,
                "snapshot_ts": snap,
                "nm_id": _safe_int(item.get("nmId")) or None,
                "chrt_id": chrt_id,
                # the report has no barcode
                "sku": None,
                "warehouse_id": warehouse_id,
                "amount": 0,
                "fulfillment_model": model,
                "parts": [],
            }
        elif not row["nm_id"]:
            row["nm_id"] = _safe_int(item.get("nmId")) or None
        qty = item.get("quantity") if "quantity" in item else item.get("amount")
        row["amount"] += _safe_int(qty)
        row["parts"].append(item)

    rows: list[dict[str, Any]] = []
    for row in grouped.values():
        row["payload"] = json.dumps(row.pop("parts"), ensure_ascii=True)
        rows.append(row)
    return rows


def _flatten_funnel_v3(item: dict[str, Any]) -> dict[str, Any]:
    """Map a v3 sales-funnel product record onto the flat field names used below.

    ``past``/``comparison`` duplicate other days, so only ``product`` and
    ``statistic.selected`` are kept in the stored payload.
    """
    product = item.get("product") or {}
    selected = (item.get("statistic") or {}).get("selected") or {}
    conversions = selected.get("conversions") or {}
    return {
        "day": (selected.get("period") or {}).get("start"),
        "nmId": product.get("nmId"),
        "openCardCount": selected.get("openCount"),
        "addToCartCount": selected.get("cartCount"),
        "ordersCount": selected.get("orderCount"),
        "ordersSumRub": selected.get("orderSum"),
        "buyoutsCount": selected.get("buyoutCount"),
        "buyoutsSumRub": selected.get("buyoutSum"),
        "cancelCount": selected.get("cancelCount"),
        "cancelSumRub": selected.get("cancelSum"),
        "addToCartConv": conversions.get("addToCartPercent"),
        "cartToOrderConv": conversions.get("cartToOrderPercent"),
        "buyoutPercent": conversions.get("buyoutPercent"),
        "addToWishlist": selected.get("addToWishlist"),
        "currency": item.get("currency"),
        "_payload": {"product": product, "selected": selected, "currency": item.get("currency")},
    }


def parse_funnel(
    records: list[dict[str, Any]], run_id: str, account_id: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in records:
        item = _flatten_funnel_v3(record) if "statistic" in record else record
        day_raw = item.get("date") or item.get("day")
        day_val = to_moscow_date(day_raw) or moscow_today()
        rows.append(
            {
                "run_id": run_id,
                "account_id": account_id,
                "day": day_val,
                "nm_id": _safe_int(item.get("nmId") or item.get("nm_id")),
                "open_card_count": _safe_int(item.get("openCardCount") or item.get("views")),
                "add_to_cart_count": _safe_int(
                    item.get("addToCartCount") or item.get("addsToCart")
                ),
                "orders_count": _safe_int(item.get("ordersCount") or item.get("orders")),
                "orders_sum_rub": _safe_float(
                    item.get("ordersSumRub") or item.get("ordersSum") or item.get("ordersRevenue")
                ),
                "buyouts_count": _safe_int(item.get("buyoutsCount") or item.get("buyouts")),
                "buyouts_sum_rub": _safe_float(item.get("buyoutsSumRub") or item.get("buyoutsSum")),
                "cancel_count": _safe_int(item.get("cancelCount") or item.get("cancels")),
                "cancel_sum_rub": _safe_float(item.get("cancelSumRub") or item.get("cancelSum")),
                "add_to_cart_conv": _safe_float(
                    item.get("addToCartConv") or item.get("addToCartCR")
                ),
                "cart_to_order_conv": _safe_float(
                    item.get("cartToOrderConv") or item.get("cartToOrderCR")
                ),
                "buyout_percent": _safe_float(item.get("buyoutPercent") or item.get("buyoutCR")),
                "add_to_wishlist": _safe_int(item.get("addToWishlist") or item.get("wishlist")),
                "currency": str(item.get("currency") or "RUB"),
                "payload": json.dumps(item.get("_payload", item), ensure_ascii=True),
            }
        )
    return rows


def build_wb_products(
    cards: list[dict[str, Any]], prices: list[dict[str, Any]] | None
) -> dict[str, dict[str, Any]]:
    """One document per card: the Content API card plus its Prices API entry.

    ``prices=None`` means the price source was not read this run; the ``price`` section is
    then left out so the history store carries the previous one over instead of recording
    a removal. With prices read, a card the list does not mention gets ``price: None``.
    """
    price_by_nm: dict[str, dict[str, Any]] = {}
    for entry in prices or []:
        nm_id = entry.get("nmID")
        if nm_id is not None:
            price_by_nm[str(nm_id)] = entry

    documents: dict[str, dict[str, Any]] = {}
    for card in cards:
        nm_id = card.get("nmID")
        if nm_id is None:
            continue
        key = str(nm_id)
        document: dict[str, Any] = {"card": card}
        if prices is not None:
            document["price"] = price_by_nm.get(key)
        documents[key] = document
    return documents


def _extract_wb_campaign_cpm(item: dict[str, Any]) -> float | None:
    if item.get("cpm") is not None:
        return float(item["cpm"])
    auto_params = item.get("autoParams")
    if isinstance(auto_params, dict):
        if auto_params.get("cpm") is not None:
            return float(auto_params["cpm"])
        nm_cpm = auto_params.get("nmCPM")
        if (
            isinstance(nm_cpm, list)
            and nm_cpm
            and isinstance(nm_cpm[0], dict)
            and nm_cpm[0].get("cpm") is not None
        ):
            return float(nm_cpm[0]["cpm"])
    united = item.get("unitedParams")
    if isinstance(united, list) and united and isinstance(united[0], dict):
        for key in ("searchCPM", "catalogCPM"):
            if united[0].get(key) is not None:
                return float(united[0][key])
    params = item.get("params")
    if (
        isinstance(params, list)
        and params
        and isinstance(params[0], dict)
        and params[0].get("price") is not None
    ):
        return float(params[0]["price"])
    # /api/advert/v3/adverts: nms[].bids[].value is in kopecks
    nms = item.get("nms")
    if isinstance(nms, list):
        for nm in nms:
            if not isinstance(nm, dict):
                continue
            bids = nm.get("bids")
            if isinstance(bids, list):
                for bid in bids:
                    if isinstance(bid, dict) and bid.get("value") is not None:
                        return round(float(bid["value"]) / 100.0, 2)
    return None


def parse_wb_campaigns(
    records: list[dict[str, Any]], *, account_id: str = "default"
) -> list[dict[str, Any]]:
    now = datetime.now(UTC).replace(tzinfo=None)
    rows: list[dict[str, Any]] = []
    for item in records:
        cid = item.get("advertId") or item.get("id")
        if cid is None:
            continue
        raw_status = item.get("status")
        if raw_status == 9:
            status = "active"
        elif raw_status == 11:
            status = "paused"
        elif raw_status == 7:
            status = "archived"
        else:
            status = str(raw_status or "unknown")
        daily_budget = item.get("dailyBudget")
        cpm = _extract_wb_campaign_cpm(item)
        settings = item.get("settings")
        settings_name = settings.get("name") if isinstance(settings, dict) else None
        rows.append(
            {
                "campaign_id": str(cid),
                "marketplace": "wb",
                "account_id": account_id,
                "title": str(
                    settings_name or item.get("name") or item.get("campaignName") or f"WB #{cid}"
                ),
                "status": status,
                "daily_budget": float(daily_budget) if daily_budget is not None else None,
                "current_cpm": cpm,
                "current_cpc": None,
                "created_at": now,
                "updated_at": now,
            }
        )
    return rows


def parse_wb_ads_daily(
    records: list[dict[str, Any]], *, run_id: str, account_id: str = "default"
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in records:
        cid = item.get("advertId") or item.get("id")
        if cid is None:
            continue
        days = item.get("days")
        if not isinstance(days, list):
            continue
        for day_item in days:
            if not isinstance(day_item, dict):
                continue
            day_raw = day_item.get("date") or day_item.get("day")
            if not day_raw:
                continue
            day_val = to_moscow_date(day_raw)
            if day_val is None:
                continue
            rows.append(
                {
                    "run_id": run_id,
                    "account_id": account_id,
                    "day": day_val,
                    "campaign_id": str(cid),
                    "impressions": _safe_int(day_item.get("views") or day_item.get("impressions")),
                    "clicks": _safe_int(day_item.get("clicks")),
                    "cost": _safe_float(day_item.get("sum") or day_item.get("cost")),
                    "orders": _safe_int(day_item.get("orders")),
                    "revenue": _safe_float(day_item.get("sum_price") or day_item.get("revenue")),
                    "payload": json.dumps(day_item, ensure_ascii=True),
                }
            )
    return rows


def _finite_float(value: Any, default: float = 0.0) -> float:
    parsed = _safe_float(value, default)
    return parsed if math.isfinite(parsed) else default


def _parse_cluster_day(raw: Any, fallback: date) -> date:
    parsed = to_moscow_date(raw)
    return parsed if parsed is not None else fallback


def parse_wb_ad_clusters(
    records: list[dict[str, Any]],
    run_id: str,
    account_id: str = "default",
    *,
    default_day: date | None = None,
) -> list[dict[str, Any]]:
    """Parse WB normquery / search cluster stats into ``raw_wb_ad_clusters_daily`` rows.

    Resilient to empty, partial, flat, and nested WB payloads (``/adv/v0/normquery/stats``,
    ``/adv/v0/normquery/list``, and ``/adv/v2/auto/stat-words``).
    """
    if not isinstance(records, list):
        return []

    fallback_day = default_day or moscow_today()
    rows: list[dict[str, Any]] = []

    for item in records:
        if not isinstance(item, dict):
            continue
        parent_cid = (
            item.get("advert_id")
            or item.get("advertId")
            or item.get("campaign_id")
            or item.get("campaignId")
            or item.get("id")
        )
        parent_nm = (
            item.get("nm_id")
            or item.get("nmId")
            or item.get("product_id")
            or item.get("productId")
            or item.get("nm")
        )
        parent_day_raw = item.get("day") or item.get("date") or item.get("to") or item.get("from")

        nested_entries: list[dict[str, Any]] = []
        for nested_key in ("stats", "clusters", "norm_queries", "normQueries", "items"):
            candidate = item.get(nested_key)
            if isinstance(candidate, list):
                nested_entries.extend(sub for sub in candidate if isinstance(sub, dict))

        excluded_raw = item.get("excluded")
        if isinstance(excluded_raw, list) and parent_cid is not None:
            for phrase in excluded_raw:
                if isinstance(phrase, str) and phrase.strip():
                    nested_entries.append({"norm_query": phrase.strip(), "excluded": True})
                elif isinstance(phrase, dict):
                    nested_entries.append({**phrase, "excluded": True})

        entries = nested_entries if nested_entries else [item]
        for entry in entries:
            raw_cid = (
                entry.get("advert_id")
                or entry.get("advertId")
                or entry.get("campaign_id")
                or entry.get("campaignId")
                or parent_cid
            )
            if raw_cid is None or str(raw_cid).strip() == "":
                continue
            campaign_id = str(raw_cid).strip()

            raw_nm = (
                entry.get("nm_id")
                or entry.get("nmId")
                or entry.get("product_id")
                or entry.get("productId")
                or entry.get("nm")
                or parent_nm
            )
            product_id = str(raw_nm).strip() if raw_nm not in (None, "", 0, "0") else ""

            norm_query = str(
                entry.get("norm_query")
                or entry.get("normQuery")
                or entry.get("query")
                or entry.get("keyword")
                or entry.get("phrase")
                or entry.get("cluster")
                or entry.get("name")
                or ""
            ).strip()
            raw_cluster_id = (
                entry.get("cluster_id")
                or entry.get("clusterId")
                or entry.get("cluster")
                or entry.get("id")
                or norm_query
            )
            cluster_id = str(raw_cluster_id or "").strip()
            if not cluster_id:
                continue
            if not norm_query:
                norm_query = cluster_id

            day_raw = entry.get("day") or entry.get("date") or entry.get("dt") or parent_day_raw
            day_val = _parse_cluster_day(day_raw, fallback_day)

            impressions = max(
                0,
                _safe_int(
                    entry.get("impressions")
                    if entry.get("impressions") is not None
                    else entry.get("views")
                    if entry.get("views") is not None
                    else entry.get("shows")
                    if entry.get("shows") is not None
                    else entry.get("count")
                ),
            )
            clicks = max(0, _safe_int(entry.get("clicks")))
            adds_to_cart = max(
                0,
                _safe_int(
                    entry.get("adds_to_cart")
                    if entry.get("adds_to_cart") is not None
                    else entry.get("addsToCart")
                    if entry.get("addsToCart") is not None
                    else entry.get("atbs")
                    if entry.get("atbs") is not None
                    else entry.get("add_to_cart")
                    if entry.get("add_to_cart") is not None
                    else entry.get("cart_count")
                ),
            )
            orders = max(
                0,
                _safe_int(
                    entry.get("orders")
                    if entry.get("orders") is not None
                    else entry.get("ordersCount")
                ),
            )
            cost = max(
                0.0,
                _finite_float(
                    entry.get("cost")
                    if entry.get("cost") is not None
                    else entry.get("sum")
                    if entry.get("sum") is not None
                    else entry.get("spend")
                    if entry.get("spend") is not None
                    else entry.get("spent")
                ),
            )
            revenue = max(
                0.0,
                _finite_float(
                    entry.get("revenue")
                    if entry.get("revenue") is not None
                    else entry.get("sum_price")
                    if entry.get("sum_price") is not None
                    else entry.get("orders_sum")
                    if entry.get("orders_sum") is not None
                    else entry.get("ordersSum")
                ),
            )
            avg_pos = max(
                0.0,
                _finite_float(
                    entry.get("avg_pos")
                    if entry.get("avg_pos") is not None
                    else entry.get("avgPos")
                    if entry.get("avgPos") is not None
                    else entry.get("avg_position")
                    if entry.get("avg_position") is not None
                    else entry.get("position")
                ),
            )
            raw_bid = (
                entry.get("current_bid")
                if entry.get("current_bid") is not None
                else entry.get("currentBid")
                if entry.get("currentBid") is not None
                else entry.get("bid")
                if entry.get("bid") is not None
                else entry.get("cpm")
                if entry.get("cpm") is not None
                else entry.get("bid_rub")
            )
            if raw_bid is not None:
                current_bid = max(0.0, _finite_float(raw_bid))
            elif entry.get("bid_kopecks") is not None:
                current_bid = max(0.0, round(_finite_float(entry.get("bid_kopecks")) / 100.0, 2))
            else:
                current_bid = 0.0

            raw_status = str(entry.get("status") or "").strip().lower()
            is_excluded = (
                entry.get("excluded") is True
                or entry.get("is_excluded") is True
                or raw_status in {"excluded", "minus", "disabled", "inactive"}
            )
            status = "excluded" if is_excluded else "active"

            rows.append(
                {
                    "run_id": run_id,
                    "account_id": account_id,
                    "day": day_val,
                    "campaign_id": campaign_id,
                    "product_id": product_id,
                    "cluster_id": cluster_id,
                    "norm_query": norm_query,
                    "impressions": impressions,
                    "clicks": clicks,
                    "adds_to_cart": adds_to_cart,
                    "orders": orders,
                    "cost": round(cost, 4),
                    "revenue": round(revenue, 4),
                    "avg_pos": round(avg_pos, 4),
                    "current_bid": round(current_bid, 2),
                    "status": status,
                    "payload": json.dumps(entry, ensure_ascii=True),
                }
            )
    return rows


def parse_sales_report_lines(
    records: list[dict[str, Any]], run_id: str, account_id: str
) -> list[dict[str, Any]]:
    """Realization report lines, each split into the finance categories (common.finance).

    Accepts both camelCase and snake_case WB API keys. Sign rules:
      Продажа -> +1, Сторно продаж -> -1,
      Возврат -> -1, Сторно возвратов -> +1,
      service/adjustment lines -> 0.
    """

    def _pick(item: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            val = item.get(key)
            if val is not None:
                return val
        return None

    rows: list[dict[str, Any]] = []
    for item in records:
        rrd_id = _safe_int(_pick(item, "rrdId", "rrd_id"))
        rr_date_raw = _pick(item, "rrDate", "rr_dt", "sale_dt")
        day = to_moscow_date(rr_date_raw) if rr_date_raw else None
        if not rrd_id or day is None:
            continue
        doc_type = str(_pick(item, "docTypeName", "doc_type_name", "doc_type") or "").strip()
        oper_name = str(
            _pick(item, "supplierOperName", "supplier_oper_name", "sellerOperName", "oper_name")
            or ""
        ).strip()
        doc_l = doc_type.lower()
        oper_l = oper_name.lower()
        is_storno = "сторно" in doc_l or "сторно" in oper_l
        has_return = "возврат" in doc_l or "возврат" in oper_l
        has_sale = ("продаж" in doc_l or "продаж" in oper_l) and not has_return
        if has_return:
            sign = 1.0 if is_storno else -1.0
        elif has_sale:
            sign = -1.0 if is_storno else 1.0
        else:
            sign = 0.0

        quantity = _safe_int(_pick(item, "quantity"))
        unit_price = _safe_float(_pick(item, "retailPriceWithDisc", "retail_price_withdisc_rub"))
        goods = abs(unit_price) * abs(quantity) if sign != 0.0 else 0.0
        for_pay_raw = _safe_float(_pick(item, "forPay", "ppvz_for_pay"))
        for_pay = sign * abs(for_pay_raw) if sign != 0.0 else 0.0
        acquiring_raw = _safe_float(_pick(item, "acquiringFee", "acquiring_fee"))
        acquiring = -sign * abs(acquiring_raw) if sign != 0.0 else 0.0
        amounts = {
            "sales": goods if sign > 0 else 0.0,
            "returns": -goods if sign < 0 else 0.0,
            "acquiring": acquiring,
            "commission": (for_pay - sign * goods - acquiring) if sign != 0.0 else 0.0,
            "logistics": -_safe_float(_pick(item, "deliveryService", "delivery_rub")),
            "reverse_logistics": 0.0,
            "storage": -_safe_float(_pick(item, "paidStorage", "storage_fee")),
            "acceptance": -_safe_float(_pick(item, "paidAcceptance", "acceptance")),
            "penalties": -_safe_float(_pick(item, "penalty")),
            "other": -_safe_float(_pick(item, "deduction"))
            + _safe_float(_pick(item, "additionalPayment", "additional_payment")),
        }
        rows.append(
            {
                "run_id": run_id,
                "account_id": account_id,
                "rrd_id": rrd_id,
                "report_id": _safe_int(_pick(item, "reportId", "realizationreport_id")),
                "report_type": _safe_int(_pick(item, "reportType", "report_type")),
                "day": day,
                "nm_id": _safe_int(_pick(item, "nmId", "nm_id")),
                "doc_type": doc_type,
                "oper_name": oper_name,
                "quantity": quantity,
                **{name: round(value, 2) for name, value in amounts.items()},
                "net_accrued": round(sum(amounts.values()), 2),
                "payload": json.dumps(item, ensure_ascii=True),
            }
        )
    return rows
