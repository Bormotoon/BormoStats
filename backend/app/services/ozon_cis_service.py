"""Additional CIS receipts and COGS absent from domestic sale accruals."""

from __future__ import annotations

import contextlib
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

import structlog

from common.article_economics import number
from common.ozon_buyouts import parse_buyouts

LOGGER = structlog.get_logger(__name__)


class OzonCisDataError(RuntimeError):
    """Raised when ClickHouse lookup required for safe CIS deduplication fails."""


def cis_adjustments(ch: Any, account_id: str, start: date, stop: date) -> dict[str, dict[str, Any]]:
    """Compute CIS buyout adjustments without date bounds on accrual search (Copilot #12, #13, #16)
    and properly track missing cost offers (Copilot #14).
    """
    params: dict[str, Any] = {"aid": account_id, "start": start, "stop": stop}
    snapshots: list[dict[str, Any]] = []
    cis_sql = (
        "SELECT day, posting_number, sku, offer_id, quantity, seller_price, "
        "amount, commission, payout, payload"
        " FROM raw_ozon_cis_buyouts FINAL WHERE account_id={aid:String}"
        " AND day BETWEEN {start:Date} AND {stop:Date} ORDER BY day"
    )
    try:
        snapshots = list(ch.query(cis_sql, parameters=params).named_results())
    except Exception as exc:
        cis_fallback_sql = (
            "SELECT day, payload FROM raw_ozon_cis_buyouts FINAL"
            " WHERE account_id={aid:String}"
            " AND day BETWEEN {start:Date} AND {stop:Date} ORDER BY day"
        )
        try:
            snapshots = list(ch.query(cis_fallback_sql, parameters=params).named_results())
        except Exception as fallback_exc:
            LOGGER.warning(
                "ozon_cis_buyouts_query_failed",
                account_id=account_id,
                error=str(fallback_exc),
                primary_error=str(exc),
            )
            raise OzonCisDataError(
                f"Failed to load raw_ozon_cis_buyouts for {account_id}: {fallback_exc}"
            ) from fallback_exc

    if not snapshots:
        return {}

    cis_rows: list[dict[str, Any]] = []
    for snap in snapshots:
        day = snap["day"]
        if isinstance(day, str):
            day = date.fromisoformat(day[:10])
        payload_str = snap.get("payload")
        if payload_str and isinstance(payload_str, str) and payload_str.strip().startswith("{"):
            try:
                parsed = parse_buyouts(json.loads(payload_str, parse_float=Decimal))
                for item in parsed:
                    cis_rows.append({**item, "day": day})
                continue
            except Exception:
                pass
        if snap.get("posting_number") and snap.get("sku"):
            qty = number(snap.get("quantity") or 1)
            seller_price = number(snap.get("seller_price") or 0)
            amount = number(snap.get("amount") or 0)
            gross = seller_price * qty
            cis_rows.append(
                {
                    "day": day,
                    "posting_number": str(snap["posting_number"]),
                    "sku": str(snap["sku"]),
                    "offer_id": str(snap.get("offer_id") or ""),
                    "quantity": qty,
                    "gross": gross,
                    "receipt": amount,
                    "deduction": gross - amount,
                }
            )

    if not cis_rows:
        return {}

    # 1. Deduplicate against domestic accruals WITHOUT bounding by date_from (Copilot #12, #13, #16)
    cis_postings = sorted({str(r["posting_number"]) for r in cis_rows if r.get("posting_number")})
    already_accrued_postings: set[str] = set()
    if cis_postings:
        try:
            found = ch.query(
                "SELECT DISTINCT JSONExtractString(payload, 'unit_number') AS posting_number"
                " FROM raw_ozon_finance_ops FINAL"
                " WHERE account_id IN {aids:Array(String)}"
                "   AND source = 'accrual_by_day'"
                "   AND JSONExtractString(payload, 'accrued_category') = 'POSTING'"
                "   AND JSONExtractString(payload, 'unit_number') IN {postings:Array(String)}",
                parameters={"aids": [account_id], "postings": cis_postings},
            ).result_rows
            already_accrued_postings = {str(row[0]) for row in found if row[0]}
        except Exception as exc:
            LOGGER.warning(
                "ozon_cis_dedup_query_failed",
                account_id=account_id,
                postings_count=len(cis_postings),
                error=str(exc),
            )
            raise OzonCisDataError(
                f"Failed to deduplicate CIS postings against raw_ozon_finance_ops: {exc}"
            ) from exc

    # 2. Fetch product costs + historical cost series + confirmed zero flags for SKU
    costs: dict[str, Decimal] = {}
    confirmed_zero_skus: set[str] = set()
    sku_to_offer: dict[str, str] = {}
    cost_history: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
    try:
        try:
            cost_sql = (
                "SELECT p.product_id AS product_id, p.offer_id AS offer_id,"
                " if(ifNull(oc.cost_price_rub,0)>0,oc.cost_price_rub,"
                "ifNull(c.cost_price_rub,0)) AS cost,"
                " ifNull(doc.is_confirmed_zero, 0) AS is_confirmed_zero"
                " FROM dim_product AS p FINAL"
                " LEFT JOIN dim_account AS da FINAL"
                " ON da.marketplace=p.marketplace AND da.account_id=p.account_id"
                " LEFT JOIN v_offer_cost AS oc"
                " ON p.marketplace=oc.marketplace AND p.account_id=oc.account_id"
                " AND p.product_id=oc.product_id"
                " LEFT JOIN dim_offer_cost AS doc FINAL"
                " ON doc.organization_id = da.organization_id AND doc.offer_id = p.offer_id"
                " LEFT JOIN dim_product_cost AS c FINAL"
                " ON p.marketplace=c.marketplace AND p.product_id=toString(c.product_id)"
                " WHERE p.marketplace='ozon' AND p.account_id={aid:String}"
            )
            cost_rows = ch.query(cost_sql, parameters={"aid": account_id}).named_results()
        except Exception:
            fallback_sql = (
                "SELECT p.product_id AS product_id, p.offer_id AS offer_id,"
                " if(ifNull(oc.cost_price_rub,0)>0,oc.cost_price_rub,"
                "ifNull(c.cost_price_rub,0)) AS cost,"
                " 0 AS is_confirmed_zero"
                " FROM dim_product AS p FINAL"
                " LEFT JOIN v_offer_cost AS oc"
                " ON p.marketplace=oc.marketplace AND p.account_id=oc.account_id"
                " AND p.product_id=oc.product_id"
                " LEFT JOIN dim_product_cost AS c FINAL"
                " ON p.marketplace=c.marketplace AND p.product_id=toString(c.product_id)"
                " WHERE p.marketplace='ozon' AND p.account_id={aid:String}"
            )
            cost_rows = ch.query(fallback_sql, parameters={"aid": account_id}).named_results()
        for r in cost_rows:
            pid_s = str(r["product_id"])
            costs[pid_s] = number(r["cost"])
            if r.get("offer_id"):
                sku_to_offer[pid_s] = str(r["offer_id"])
            if int(r.get("is_confirmed_zero") or 0) == 1:
                confirmed_zero_skus.add(pid_s)
    except Exception:
        pass

    # FIN-05: historical offer cost series (effective_day <= sale_day)
    with contextlib.suppress(Exception):
        hist_rows = ch.query(
            "SELECT h.offer_id AS offer_id, h.effective_day AS effective_day,"
            " h.cost_price_rub AS cost_price_rub"
            " FROM dim_offer_cost_history AS h FINAL"
            " INNER JOIN dim_account AS da FINAL"
            "   ON da.organization_id = h.organization_id"
            " WHERE da.marketplace = 'ozon' AND da.account_id = {aid:String}"
            " ORDER BY h.offer_id, h.effective_day ASC",
            parameters={"aid": account_id},
        ).named_results()
        for hr in hist_rows:
            off = str(hr.get("offer_id") or "")
            eff_raw = hr.get("effective_day")
            if not off or eff_raw is None:
                continue
            eff_d = (
                date.fromisoformat(str(eff_raw)[:10]) if not isinstance(eff_raw, date) else eff_raw
            )
            cost_history[off].append((eff_d, number(hr.get("cost_price_rub") or 0)))

    def _resolve_cis_unit_cost(sku_key: str, offer_key: str, on_day: date) -> Decimal:
        eff_offer = offer_key or sku_to_offer.get(sku_key, "")
        if eff_offer and eff_offer in cost_history:
            eligible = [val for d, val in cost_history[eff_offer] if d <= on_day]
            if eligible:
                return eligible[-1]
        return costs.get(sku_key, Decimal(0))

    # 3. Aggregate adjustments by day (deduped by posting_number + sku)
    seen_cis: set[tuple[str, str]] = set()
    result: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "receipts": Decimal(0),
            "cogs": Decimal(0),
            "qty": Decimal(0),
            "revenue": Decimal(0),
            "commission": Decimal(0),
            "missing_costs": 0,
            "missing_cost_offers": set(),
        }
    )

    for r in cis_rows:
        posting = str(r["posting_number"])
        sku_str = str(r["sku"])
        if posting in already_accrued_postings or (posting, sku_str) in seen_cis:
            continue
        seen_cis.add((posting, sku_str))

        day_key = r["day"].isoformat() if isinstance(r["day"], date) else str(r["day"])
        target = result[day_key]

        qty = Decimal(str(r["quantity"]))
        gross = Decimal(str(r["gross"]))
        receipt = Decimal(str(r["receipt"]))
        deduction = Decimal(str(r["deduction"]))

        target["qty"] += qty
        target["revenue"] += gross
        target["receipts"] += receipt
        target["commission"] += deduction

        row_day = r["day"] if isinstance(r["day"], date) else date.fromisoformat(str(r["day"])[:10])
        unit_cost = _resolve_cis_unit_cost(sku_str, str(r.get("offer_id") or ""), row_day)
        if unit_cost <= 0 and sku_str not in confirmed_zero_skus:
            target["missing_costs"] += 1
            target["missing_cost_offers"].add(r.get("offer_id") or sku_str)
        else:
            target["cogs"] += qty * unit_cost

    return result
