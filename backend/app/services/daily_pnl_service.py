"""Daily dashboard P&L; calendar allocation is explicit and cent-exact."""

from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import structlog
from app.services.pnl_service import PnlService
from app.services.supply_batch_service import SupplyBatchService
from app.services.tax_settings_service import TaxSettingsService
from app.services.tenancy import filter_active_accounts

from common.article_economics import AccrualEconomics
from common.cogs_resolver import CogsMethod, InventoryEvent, resolve_cogs_multi_sku
from common.finance import allocate_amount
from common.financing_math import build_repayment_schedule
from common.fulfillment import expand_fulfillment_filter, normalize_fulfillment_model
from common.ozon_buyouts import parse_buyouts
from common.pnl_tax import calculate_tax

LOGGER = structlog.get_logger(__name__)

CENT = Decimal("0.01")


def allocate(amount: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Allocate a monthly amount with deterministic kopeck-exact rounding."""
    return allocate_amount(amount, weights)


class DailyPnlService:
    def __init__(self, ch: Any, organization_id: str) -> None:
        self.ch = ch
        self.org = organization_id

    def build(
        self,
        start: date,
        stop: date,
        marketplace: str = "",
        account_id: str = "",
        fulfillment_model: str = "",
        cogs_method: str | None = None,
    ) -> dict[str, Any]:
        resolved_cogs_method = SupplyBatchService(self.ch, self.org).resolve_cogs_method(
            cogs_method
        )
        allowed_models = expand_fulfillment_filter(fulfillment_model)
        first = start.replace(day=1)
        last = stop.replace(day=calendar.monthrange(stop.year, stop.month)[1])
        params: dict[str, Any] = dict(
            oid=self.org, start=first, stop=last, mp=marketplace, aid=account_id
        )
        if allowed_models:
            params["allowed_models"] = list(allowed_models)
        raw_accounts = [
            (str(r[0]), str(r[1]))
            for r in self.ch.query(
                "SELECT marketplace,account_id FROM dim_account FINAL"
                " WHERE organization_id={oid:String}"
                " AND ({mp:String}='' OR marketplace={mp:String})"
                " AND ({aid:String}='' OR account_id={aid:String})",
                parameters=params,
            ).result_rows
        ]
        accounts = filter_active_accounts(self.ch, raw_accounts, self.org)
        if not accounts:
            accounts = raw_accounts
        params["accounts"] = accounts
        scope = (
            " AND (marketplace,account_id) IN {accounts:Array(Tuple(String, String))}"
            if accounts
            else " AND 1=0"
        )
        rows: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
            lambda: dict(
                revenue=Decimal(0),
                net_accrued=Decimal(0),
                cogs=Decimal(0),
                ads=Decimal(0),
                ads_in_accrued=Decimal(0),
                buyer=Decimal(0),
                tax=Decimal(0),
                external=Decimal(0),
                qty=Decimal(0),
                missing_costs=0,
                tax_status="disabled",
            )
        )
        fin_days: set[str] = set()
        fin_keys: set[tuple[str, str, str]] = set()
        fin_model_filter = (
            " AND fulfillment_model IN {allowed_models:Array(String)}" if allowed_models else ""
        )
        for r in self.ch.query(
            "SELECT day,marketplace,account_id,sales+returns AS revenue,net_accrued,"
            "if(marketplace='ozon',-details['loans_and_factoring'],0) AS financing,"
            "if(marketplace='ozon',"
            "  greatest(-details['pay_per_click'],0)"
            "  + greatest(-details['promotion_with_cost_per_order'],0)"
            "  + greatest(-details['brand_promotion'],0)"
            "  + greatest(-details['banner'],0)"
            "  + greatest(-details['stars'],0)"
            "  + greatest(-details['marketing'],0)"
            "  + greatest(-details['promotion'],0)"
            "  + greatest(-details['advertising'],0)"
            "  + greatest(-details['cpc'],0)"
            "  + greatest(-details['cpo'],0)"
            "  + greatest(-details['search_promotion'],0),"
            "0) AS ads"
            " FROM mrt_finance_daily FINAL WHERE day BETWEEN {start:Date} AND {stop:Date}"
            + scope
            + fin_model_filter,
            parameters=params,
        ).named_results():
            day_str = str(r["day"])
            fin_days.add(day_str)
            fin_keys.add((day_str, str(r["marketplace"]), str(r["account_id"])))
            target = rows[(day_str, r["marketplace"], r["account_id"])]
            for k in ("revenue", "net_accrued"):
                target[k] += Decimal(str(r[k]))
            ozon_fin_ads = Decimal(str(r.get("ads") or 0))
            target["ads"] += ozon_fin_ads
            target["ads_in_accrued"] += ozon_fin_ads
            target["net_accrued"] += Decimal(str(r.get("financing") or 0))

        excluded_unattributed = Decimal(0)
        if allowed_models:
            try:
                for r in self.ch.query(
                    "SELECT sum(net_accrued) AS net_accrued,"
                    " sum(if(marketplace='ozon',-details['loans_and_factoring'],0)) AS financing"
                    " FROM mrt_finance_daily FINAL"
                    " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND fulfillment_model = ''" + scope,
                    parameters={**params, "dfrom": start, "dto": stop},
                ).named_results():
                    excluded_unattributed += Decimal(str(r.get("net_accrued") or 0)) + Decimal(
                        str(r.get("financing") or 0)
                    )
            except Exception:
                pass

        warnings: list[str] = []
        ads_loaded = any(r["ads"] != Decimal(0) for r in rows.values())
        wb_ym_accounts = [(mp, aid) for mp, aid in accounts if mp in ("wb", "ym")]
        if wb_ym_accounts and allowed_models:
            try:
                for r in self.ch.query(
                    "SELECT sum(cost) AS ads_cost FROM mrt_ads_daily FINAL"
                    " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND marketplace IN ('wb', 'ym')"
                    " AND (marketplace, account_id) IN"
                    " {wb_ym_accounts:Array(Tuple(String, String))}",
                    parameters={"dfrom": start, "dto": stop, "wb_ym_accounts": wb_ym_accounts},
                ).named_results():
                    excluded_unattributed -= Decimal(str(r.get("ads_cost") or 0))
            except Exception:
                pass
        if wb_ym_accounts and not allowed_models:
            ads_sql = (
                "SELECT day, marketplace, account_id, sum(cost) AS ads_cost "
                "FROM mrt_ads_daily FINAL "
                "WHERE day BETWEEN {start:Date} AND {stop:Date} "
                "AND marketplace IN ('wb', 'ym') "
                "AND (marketplace, account_id) IN {wb_ym_accounts:Array(Tuple(String, String))} "
                "GROUP BY day, marketplace, account_id"
            )
            try:
                for r in self.ch.query(
                    ads_sql,
                    parameters={
                        "start": first,
                        "stop": last,
                        "wb_ym_accounts": wb_ym_accounts,
                    },
                ).named_results():
                    ads_loaded = True
                    target = rows[(str(r["day"]), r["marketplace"], r["account_id"])]
                    target["ads"] += Decimal(str(r["ads_cost"]))
            except Exception:
                LOGGER.exception(
                    "daily_pnl_ads_query_failed",
                    organization_id=self.org,
                    accounts=wb_ym_accounts,
                )
                warnings.append("Не удалось загрузить расходы на рекламу WB/ЯМ из ClickHouse.")

        # Track WB/YM netting ads already deducted inside net_accrued so FIN-01 never double-counts
        wb_accounts_for_netting = [aid for mp, aid in accounts if mp == "wb"]
        if wb_accounts_for_netting and not allowed_models:
            try:
                for r in self.ch.query(
                    "SELECT day, account_id,"
                    " sumIf(greatest(-other, 0),"
                    "  positionCaseInsensitiveUTF8(oper_name, 'продвижен') > 0"
                    "  OR positionCaseInsensitiveUTF8(oper_name, 'реклам') > 0"
                    "  OR positionCaseInsensitiveUTF8(oper_name, 'вб.продвижение') > 0"
                    "  OR positionCaseInsensitiveUTF8(oper_name, 'бонус') > 0"
                    " ) AS deducted_cost"
                    " FROM raw_wb_sales_report FINAL"
                    " WHERE account_id IN {aids:Array(String)}"
                    " AND day BETWEEN {start:Date} AND {stop:Date}"
                    " GROUP BY day, account_id",
                    parameters={
                        "aids": wb_accounts_for_netting,
                        "start": first,
                        "stop": last,
                    },
                ).named_results():
                    rows[(str(r["day"]), "wb", str(r["account_id"]))]["ads_in_accrued"] += Decimal(
                        str(r.get("deducted_cost") or 0)
                    )
            except Exception:
                LOGGER.debug("daily_pnl_wb_netting_ads_query_failed", organization_id=self.org)
        ym_accounts_for_netting = [aid for mp, aid in accounts if mp == "ym"]
        if ym_accounts_for_netting and not allowed_models:
            try:
                for r in self.ch.query(
                    "SELECT event_date AS day, account_id,"
                    " sumIf(-amount, amount < 0 AND payout = 0 AND match("
                    "  lowerUTF8(trim(concat(service_type, ' ', transaction_type))),"
                    "  'буст.*продаж|продаж.*буст|boost|буст|продвижен'"
                    " )) AS deducted_cost"
                    " FROM raw_ym_finance FINAL"
                    " WHERE account_id IN {aids:Array(String)}"
                    " AND event_date BETWEEN {start:Date} AND {stop:Date}"
                    " GROUP BY event_date, account_id",
                    parameters={
                        "aids": ym_accounts_for_netting,
                        "start": first,
                        "stop": last,
                    },
                ).named_results():
                    rows[(str(r["day"]), "ym", str(r["account_id"]))]["ads_in_accrued"] += Decimal(
                        str(r.get("deducted_cost") or 0)
                    )
            except Exception:
                LOGGER.debug("daily_pnl_ym_netting_ads_query_failed", organization_id=self.org)

        # Same COGS fallback as monthly P&L; never silently hide missing costs.
        sql = (
            """SELECT s.day AS day,s.marketplace AS marketplace,s.account_id AS account_id,
            sum(s.qty) AS qty,
            sumIf(s.price_gross * s.qty, s.is_return = 0) AS sales_revenue,
            sumIf(s.price_gross * abs(s.qty), s.is_return = 1) AS returns_amount,
            sumIf(
                coalesce(
                    nullIf(s.buyer_price, 0),
                    if(
                        s.marketplace = 'ym',
                        coalesce(
                            nullIf(JSONExtractFloat(s.meta_json, 'item', 'buyerPrice'), 0),
                            nullIf(JSONExtractFloat(s.meta_json, 'raw', 'item', 'buyerPrice'), 0),
                            nullIf(
                                arraySum(
                                    pr -> if(
                                        upperUTF8(JSONExtractString(pr, 'type')) = 'BUYER',
                                        if(
                                            JSONExtract(pr, 'costPerItem', 'Nullable(Float64)')
                                            IS NOT NULL,
                                            JSONExtractFloat(pr, 'costPerItem'),
                                            JSONExtractFloat(pr, 'total') / greatest(abs(s.qty), 1)
                                        ),
                                        0
                                    ),
                                    if(
                                        JSONLength(s.meta_json, 'item', 'prices') > 0,
                                        JSONExtractArrayRaw(s.meta_json, 'item', 'prices'),
                                        JSONExtractArrayRaw(s.meta_json, 'raw', 'item', 'prices')
                                    )
                                ),
                                0
                            )
                        ),
                        CAST(NULL, 'Nullable(Float64)')
                    )
                ) * s.qty,
                coalesce(
                    nullIf(s.buyer_price, 0),
                    if(
                        s.marketplace = 'ym',
                        coalesce(
                            nullIf(JSONExtractFloat(s.meta_json, 'item', 'buyerPrice'), 0),
                            nullIf(JSONExtractFloat(s.meta_json, 'raw', 'item', 'buyerPrice'), 0),
                            nullIf(
                                arraySum(
                                    pr -> if(
                                        upperUTF8(JSONExtractString(pr, 'type')) = 'BUYER',
                                        if(
                                            JSONExtract(pr, 'costPerItem', 'Nullable(Float64)')
                                            IS NOT NULL,
                                            JSONExtractFloat(pr, 'costPerItem'),
                                            JSONExtractFloat(pr, 'total') / greatest(abs(s.qty), 1)
                                        ),
                                        0
                                    ),
                                    if(
                                        JSONLength(s.meta_json, 'item', 'prices') > 0,
                                        JSONExtractArrayRaw(s.meta_json, 'item', 'prices'),
                                        JSONExtractArrayRaw(s.meta_json, 'raw', 'item', 'prices')
                                    )
                                ),
                                0
                            )
                        ),
                        CAST(NULL, 'Nullable(Float64)')
                    )
                ) IS NOT NULL
            ) AS net_buyer_revenue,
            countIf(
                coalesce(
                    nullIf(s.buyer_price, 0),
                    if(
                        s.marketplace = 'ym',
                        coalesce(
                            nullIf(JSONExtractFloat(s.meta_json, 'item', 'buyerPrice'), 0),
                            nullIf(JSONExtractFloat(s.meta_json, 'raw', 'item', 'buyerPrice'), 0),
                            nullIf(
                                arraySum(
                                    pr -> if(
                                        upperUTF8(JSONExtractString(pr, 'type')) = 'BUYER',
                                        if(
                                            JSONExtract(pr, 'costPerItem', 'Nullable(Float64)')
                                            IS NOT NULL,
                                            JSONExtractFloat(pr, 'costPerItem'),
                                            JSONExtractFloat(pr, 'total') / greatest(abs(s.qty), 1)
                                        ),
                                        0
                                    ),
                                    if(
                                        JSONLength(s.meta_json, 'item', 'prices') > 0,
                                        JSONExtractArrayRaw(s.meta_json, 'item', 'prices'),
                                        JSONExtractArrayRaw(s.meta_json, 'raw', 'item', 'prices')
                                    )
                                ),
                                0
                            )
                        ),
                        CAST(NULL, 'Nullable(Float64)')
                    )
                ) IS NULL
            ) AS missing_buyer,
            sum(s.payout) AS payout_after_commission,
            sum(s.qty * if(ifNull(oc.cost_price_rub,0)>0,
                           oc.cost_price_rub,
                           if({oid:String}='default', ifNull(c.cost_price_rub,0), 0))) AS cogs,
            countIf(s.qty!=0 AND ifNull(oc.cost_price_rub,0)<=0
                    AND if({oid:String}='default',
                           ifNull(c.cost_price_rub,0), 0)<=0) AS missing_costs
            FROM stg_sales AS s FINAL
            LEFT JOIN dim_product_cost AS c FINAL
              ON s.marketplace=c.marketplace AND s.product_id=toString(c.product_id)
            LEFT JOIN v_offer_cost AS oc
              ON s.marketplace=oc.marketplace AND s.account_id=oc.account_id
              AND s.product_id=oc.product_id
            WHERE s.day BETWEEN {start:Date} AND {stop:Date}
            AND (s.marketplace,s.account_id) IN (
              SELECT marketplace,account_id FROM dim_account FINAL
              WHERE organization_id={oid:String}
            )
            AND ({mp:String}='' OR s.marketplace={mp:String})
            AND ({aid:String}='' OR s.account_id={aid:String})
            """
            + (
                " AND s.fulfillment_model IN {allowed_models:Array(String)} "
                if allowed_models
                else ""
            )
            + """GROUP BY s.day,s.marketplace,s.account_id"""
        )
        total_sales_revenue = Decimal(0)
        total_returns_amount = Decimal(0)
        total_payout_after_comm = Decimal(0)
        sales_keys: set[tuple[str, str, str]] = set()
        for r in self.ch.query(sql, parameters=params).named_results():
            day_str = str(r["day"])
            mp_str = str(r["marketplace"])
            aid_str = str(r["account_id"])
            if start.isoformat() <= day_str <= stop.isoformat() and (
                Decimal(str(r.get("qty") or 0)) != Decimal(0)
                or Decimal(str(r.get("sales_revenue") or 0)) != Decimal(0)
                or Decimal(str(r.get("returns_amount") or 0)) != Decimal(0)
            ):
                sales_keys.add((day_str, mp_str, aid_str))
            target = rows[(day_str, mp_str, aid_str)]
            for k in ("qty", "cogs"):
                target[k] += Decimal(str(r[k]))
            target["missing_costs"] += r["missing_costs"]
            if (
                mp_str in ("wb", "ym")
                and "net_buyer_revenue" in r
                and (
                    int(r.get("missing_buyer") or 0) == 0
                    or Decimal(str(r.get("net_buyer_revenue") or 0)) != Decimal(0)
                )
            ):
                target["buyer"] = Decimal(str(r.get("net_buyer_revenue") or 0))
            if start.isoformat() <= day_str <= stop.isoformat():
                total_sales_revenue += Decimal(str(r.get("sales_revenue") or 0))
                total_returns_amount += Decimal(str(r.get("returns_amount") or 0))
                total_payout_after_comm += Decimal(str(r.get("payout_after_commission") or 0))

        # Buyer prices and signed returns, not seller prices or payouts.
        for mp, aid in accounts:
            if mp != "ozon":
                continue
            p = {**params, "account": aid}
            engines: dict[str, AccrualEconomics] = defaultdict(AccrualEconomics)
            ops_sql = (
                "SELECT payload FROM raw_ozon_finance_ops FINAL WHERE account_id={account:String}"
                " AND source='accrual_by_day'"
                " AND operation_ts>=toDateTime({start:Date},'Europe/Moscow')"
                " AND operation_ts<toDateTime(addDays({stop:Date},1),'Europe/Moscow')"
            )
            for r in self.ch.query(ops_sql, parameters=p).named_results():
                try:
                    payload = json.loads(r["payload"], parse_float=Decimal)
                except Exception:
                    continue
                op_day = str(payload.get("date") or payload.get("operation_date") or "")[:10]
                if len(op_day) != 10:
                    continue
                if allowed_models:
                    schema = normalize_fulfillment_model(
                        (payload.get("posting") or {}).get("delivery_schema"),
                        marketplace="ozon",
                    )
                    if schema not in allowed_models:
                        continue
                engines[op_day].add(payload)

            # Query buyouts from raw_ozon_cis_buyouts
            buyout_records: list[dict[str, Any]] = []
            cis_sql = (
                "SELECT day, sku, offer_id, product_name AS title,"
                " seller_price AS price, quantity, amount, payload "
                "FROM raw_ozon_cis_buyouts FINAL"
                " WHERE account_id={account:String}"
                " AND day BETWEEN {start:Date} AND {stop:Date} ORDER BY day"
            )
            try:
                buyout_records = list(self.ch.query(cis_sql, parameters=p).named_results())
            except Exception:
                LOGGER.exception(
                    "daily_pnl_cis_query_failed",
                    organization_id=self.org,
                    account_id=aid,
                )
                warnings.append("Не удалось загрузить данные СНГ-выкупов Ozon из ClickHouse.")
            if not buyout_records:
                cis_fallback_sql = (
                    "SELECT day, payload FROM raw_ozon_cis_buyouts FINAL"
                    " WHERE account_id={account:String}"
                    " AND day BETWEEN {start:Date} AND {stop:Date} ORDER BY day"
                )
                try:
                    buyout_records = list(
                        self.ch.query(cis_fallback_sql, parameters=p).named_results()
                    )
                except Exception:
                    LOGGER.exception(
                        "daily_pnl_cis_fallback_query_failed",
                        organization_id=self.org,
                        account_id=aid,
                    )

            domestic = {
                k: v for engine in engines.values() for k, v in engine.domestic_sales.items()
            }
            seen: dict[tuple[str, str], dict[str, Any]] = {}
            for r in buyout_records:
                if allowed_models:
                    continue
                engine = engines[str(r["day"])]
                engine.domestic_sales.update(domestic)
                engine.seen_buyouts = seen
                payload_raw = r.get("payload")
                if (
                    payload_raw
                    and isinstance(payload_raw, str)
                    and payload_raw.strip().startswith("{")
                    and '"products"' in payload_raw
                ):
                    payload = json.loads(payload_raw, parse_float=Decimal)
                    payload["products"] = [
                        v
                        for v in payload.get("products") or []
                        if (str(v.get("posting_number")), str(v.get("sku"))) not in domestic
                    ]
                    engine.add_buyouts(r["day"], payload)
                elif r.get("sku"):
                    posting = str(r.get("offer_id") or r.get("sku"))
                    sku = str(r["sku"])
                    if (posting, sku) not in domestic:
                        qty = Decimal(str(r.get("quantity") or 1))
                        price = Decimal(str(r.get("price") or 0))
                        amt = Decimal(str(r.get("amount") or 0))
                        p_obj = {
                            "products": [
                                {
                                    "sku": sku,
                                    "posting_number": posting,
                                    "offer_id": str(r.get("offer_id") or ""),
                                    "name": str(r.get("title") or ""),
                                    "quantity": qty,
                                    "seller_price_per_instance": price,
                                    "amount": amt,
                                }
                            ]
                        }
                        engine.add_buyouts(r["day"], p_obj)
            for day, engine in engines.items():
                rows[(day, mp, aid)]["buyer"] = sum(
                    (
                        v["buyer_revenue"] + v.get("buyer_cis", Decimal(0))
                        for v in engine.rows.values()
                    ),
                    Decimal(0),
                )

        # Fallback buyer prices from mrt_sales_daily only when stg_sales did not populate them
        wb_ym_accounts = [(mp, aid) for mp, aid in accounts if mp in ("wb", "ym")]
        missing_buyer_days = [
            (mp, aid)
            for mp, aid in wb_ym_accounts
            if all(
                rows[(d, mp, aid)]["buyer"] == Decimal(0)
                for d in [
                    (first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)
                ]
            )
        ]
        if missing_buyer_days:
            buyer_sql = (
                "SELECT day, marketplace, account_id,"
                " sumIf(buyer_revenue, buyer_revenue IS NOT NULL) AS buyer_sum,"
                " countIf(buyer_revenue IS NULL AND qty > 0) AS missing_buyer"
                " FROM mrt_sales_daily FINAL"
                " WHERE marketplace IN ('wb', 'ym')"
                " AND account_id IN {aids:Array(String)}"
                " AND day BETWEEN {start:Date} AND {stop:Date}"
                + (
                    " AND fulfillment_model IN {allowed_models:Array(String)}"
                    if allowed_models
                    else ""
                )
                + " GROUP BY day, marketplace, account_id"
            )
            try:
                for r in self.ch.query(
                    buyer_sql,
                    parameters={
                        "aids": list({aid for _, aid in missing_buyer_days}),
                        "start": first,
                        "stop": last,
                        **({"allowed_models": list(allowed_models)} if allowed_models else {}),
                    },
                ).named_results():
                    if (str(r["marketplace"]), str(r["account_id"])) in missing_buyer_days and int(
                        r.get("missing_buyer") or 0
                    ) == 0:
                        rows[(str(r["day"]), str(r["marketplace"]), str(r["account_id"]))][
                            "buyer"
                        ] = Decimal(str(r["buyer_sum"] or 0))
            except Exception:
                LOGGER.debug("daily_pnl_buyer_revenue_query_failed", organization_id=self.org)

        wb_accounts = [aid for mp, aid in accounts if mp == "wb"]
        if wb_accounts and not allowed_models:
            wb_report_sql = (
                "SELECT day, account_id, sum(multiIf("
                "positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                "if(JSONHas(payload, 'docTypeName'), JSONExtractString(payload, 'docTypeName'), "
                "JSONExtractString(payload, 'doc_type_name'))), 'сторно') > 0 "
                "AND positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                "if(JSONHas(payload, 'docTypeName'), JSONExtractString(payload, 'docTypeName'), "
                "JSONExtractString(payload, 'doc_type_name'))), 'возврат') > 0, "
                "abs(if(JSONHas(payload, 'retailAmount'), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2))), "
                "positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                "if(JSONHas(payload, 'docTypeName'), JSONExtractString(payload, 'docTypeName'), "
                "JSONExtractString(payload, 'doc_type_name'))), 'сторно') > 0 "
                "AND positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                "if(JSONHas(payload, 'docTypeName'), JSONExtractString(payload, 'docTypeName'), "
                "JSONExtractString(payload, 'doc_type_name'))), 'продаж') > 0, "
                "-abs(if(JSONHas(payload, 'retailAmount'), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2))), "
                "lowerUTF8(if(doc_type != '', doc_type, "
                "if(JSONHas(payload, 'docTypeName'), JSONExtractString(payload, 'docTypeName'), "
                "JSONExtractString(payload, 'doc_type_name')))) LIKE 'продаж%', "
                "if(JSONHas(payload, 'retailAmount'), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2)), "
                "lowerUTF8(if(doc_type != '', doc_type, "
                "if(JSONHas(payload, 'docTypeName'), JSONExtractString(payload, 'docTypeName'), "
                "JSONExtractString(payload, 'doc_type_name')))) LIKE 'возврат%', "
                "-abs(if(JSONHas(payload, 'retailAmount'), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2))), "
                "toDecimal64(0, 2)"
                ")) AS retail_base "
                "FROM raw_wb_sales_report FINAL "
                "WHERE account_id IN {wb_aids:Array(String)} "
                "AND day BETWEEN {start:Date} AND {stop:Date} "
                "GROUP BY day, account_id"
            )
            try:
                for r in self.ch.query(
                    wb_report_sql,
                    parameters={"wb_aids": wb_accounts, "start": first, "stop": last},
                ).named_results():
                    retail_val = Decimal(str(r["retail_base"] or 0))
                    if retail_val != Decimal(0):
                        rows[(str(r["day"]), "wb", r["account_id"])]["buyer"] = retail_val
            except Exception:
                LOGGER.exception(
                    "daily_pnl_wb_sales_report_query_failed",
                    organization_id=self.org,
                    wb_accounts=wb_accounts,
                )
                warnings.append("Не удалось загрузить отчёт реализации WB из ClickHouse.")

        pnl_kwargs: dict[str, Any] = {"fulfillment_model": fulfillment_model}
        if resolved_cogs_method != "flat":
            pnl_kwargs["cogs_method"] = resolved_cogs_method
        monthly = {
            (r.month[:7], r.marketplace, r.account_id): r
            for r in PnlService(self.ch, self.org).get_pnl(
                first, last, marketplace, account_id, **pnl_kwargs
            )
            if r.marketplace
        }
        from app.services.ozon_cis_service import OzonCisDataError, cis_adjustments

        cis_lookup_failed = False
        for mp, aid in accounts:
            if mp == "ozon" and not allowed_models:
                try:
                    cis_map = cis_adjustments(self.ch, aid, first, last)
                except OzonCisDataError:
                    cis_lookup_failed = True
                    continue
                for day, extra in cis_map.items():
                    target = rows[(day, mp, aid)]
                    target["revenue"] += extra["revenue"]
                    target["net_accrued"] += extra["receipts"]
                    target["cogs"] += extra["cogs"]
                    target["qty"] += extra["qty"]

        if resolved_cogs_method in ("fifo", "weighted_avg"):
            self._apply_cogs_method(
                rows,
                accounts=accounts,
                first=first,
                last=last,
                method=resolved_cogs_method,
                allowed_models=allowed_models,
            )

        tax_profiles = TaxSettingsService(self.ch, self.org).resolve_many(accounts)
        month = first
        while month <= last:
            count = calendar.monthrange(month.year, month.month)[1]
            days = [month + timedelta(days=i) for i in range(count)]
            for mp, aid in accounts:
                keys = [(d.isoformat(), mp, aid) for d in days]
                monthly_row = monthly.get((month.isoformat()[:7], mp, aid))
                profile = tax_profiles.get((mp, aid))
                if profile is not None and profile.is_active:
                    weights = [rows[k]["buyer"] for k in keys]
                    if sum(weights, Decimal(0)) <= Decimal(0):
                        weights = [max(Decimal(0), rows[k]["revenue"]) for k in keys]
                    if sum(weights, Decimal(0)) <= Decimal(0):
                        weights = [max(Decimal(0), rows[k]["qty"]) for k in keys]
                    confirmed = monthly_row is not None and monthly_row.tax_status == "confirmed"
                    m_tax_err = getattr(monthly_row, "tax_error_reason", None)
                    if m_tax_err and m_tax_err not in warnings:
                        warnings.append(m_tax_err)
                    if confirmed and monthly_row is not None and monthly_row.tax_rub is not None:
                        amount = Decimal(str(monthly_row.tax_rub))
                    else:
                        month_rev = sum((rows[k]["buyer"] for k in keys), Decimal(0))
                        if month_rev <= Decimal(0):
                            month_rev = sum((rows[k]["revenue"] for k in keys), Decimal(0))
                        month_profit_before = sum(
                            (
                                rows[k]["net_accrued"]
                                - rows[k]["cogs"]
                                - (rows[k]["ads"] - rows[k]["ads_in_accrued"])
                                for k in keys
                            ),
                            Decimal(0),
                        )
                        amount = calculate_tax(
                            profile,
                            revenue_base=month_rev,
                            profit_before_tax=month_profit_before,
                        ).total_tax_rub
                    for key, part in zip(keys, allocate(amount, weights), strict=True):
                        rows[key]["tax"] = part
                        rows[key]["tax_status"] = "allocated_report" if confirmed else "estimated"
            month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)

        external: dict[str, Decimal] = defaultdict(Decimal)
        expense_sql = (
            "SELECT month, expense_date, amount_rub FROM dim_additional_expense FINAL"
            " WHERE organization_id={oid:String} AND month BETWEEN {start:Date} AND {stop:Date}"
        )
        for r in self.ch.query(expense_sql, parameters=params).named_results():
            if r.get("expense_date") is not None:
                exp_day = str(r["expense_date"])
                exp_amt = Decimal(str(r["amount_rub"]))
                if allowed_models:
                    if start.isoformat() <= exp_day <= stop.isoformat():
                        excluded_unattributed -= exp_amt
                    continue
                external[exp_day] += exp_amt
                continue
            month_val = r["month"]
            if isinstance(month_val, str):
                month_val = date.fromisoformat(month_val[:10])
            count = calendar.monthrange(month_val.year, month_val.month)[1]
            for i, part in enumerate(allocate(Decimal(str(r["amount_rub"])), [Decimal(1)] * count)):
                exp_day = (month_val + timedelta(days=i)).isoformat()
                if allowed_models:
                    if start.isoformat() <= exp_day <= stop.isoformat():
                        excluded_unattributed -= part
                else:
                    external[exp_day] += part

        items: list[dict[str, Any]] = []
        stocks: dict[str, dict[str, Any]] = {}
        stock_sql = """SELECT s.day AS day, sum(s.stock_end) AS stock,
            sum(s.stock_end * if(ifNull(oc.cost_price_rub,0)>0,
                                 oc.cost_price_rub,
                                 if({oid:String}='default',
                                    ifNull(c.cost_price_rub,0), 0))) AS stock_cost
            FROM mrt_stock_daily AS s FINAL
            LEFT JOIN dim_product_cost AS c FINAL
              ON s.marketplace=c.marketplace AND s.product_id=toString(c.product_id)
            LEFT JOIN v_offer_cost AS oc
              ON s.marketplace=oc.marketplace AND s.account_id=oc.account_id
              AND s.product_id=oc.product_id
            WHERE s.day BETWEEN {start:Date} AND {stop:Date}
            AND (s.marketplace,s.account_id) IN (
              SELECT marketplace,account_id FROM dim_account FINAL
              WHERE organization_id={oid:String}
            )
            AND ({mp:String}='' OR s.marketplace={mp:String})
            AND ({aid:String}='' OR s.account_id={aid:String})
            GROUP BY s.day"""
        for r in self.ch.query(stock_sql, parameters=params).named_results():
            stocks[str(r["day"])] = r

        daily_ext_ad: dict[str, Decimal] = defaultdict(Decimal)
        daily_buyout_rev: dict[str, Decimal] = defaultdict(Decimal)
        daily_buyout_extra: dict[str, Decimal] = defaultdict(Decimal)
        if accounts:
            try:
                allowed_sku_keys: set[tuple[str, str, str]] | None = None
                ym_allowed_aids: set[str] | None = None
                if allowed_models:
                    allowed_sku_keys = set()
                    ym_allowed_aids = set()
                    with_sales_models = self.ch.query(
                        "SELECT DISTINCT marketplace, account_id, toString(product_id)"
                        " FROM stg_sales FINAL"
                        " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                        " AND fulfillment_model IN {allowed_models:Array(String)}" + scope,
                        parameters={**params, "dfrom": start, "dto": stop},
                    ).result_rows
                    for sr in with_sales_models:
                        allowed_sku_keys.add((str(sr[0]), str(sr[1]), str(sr[2])))
                    ym_aids = [aid for mp_c, aid in accounts if mp_c == "ym"]
                    if ym_aids:
                        try:
                            for c_aid, c_type in self.ch.query(
                                "SELECT account_id, campaign_type FROM raw_ym_campaigns FINAL"
                                " WHERE account_id IN {ym_aids:Array(String)}",
                                parameters={"ym_aids": ym_aids},
                            ).result_rows:
                                ym_m = (
                                    normalize_fulfillment_model(c_type, marketplace="ym") or "FBY"
                                )
                                if ym_m in allowed_models:
                                    ym_allowed_aids.add(str(c_aid))
                        except Exception:
                            if "FBY" in allowed_models:
                                ym_allowed_aids.update(ym_aids)

                adj_sql = (
                    "SELECT event_date, marketplace, account_id, product_id,"
                    " kind, qty, unit_buyout_rub, extra_cost_rub, total_amount_rub"
                    " FROM dim_sku_adjustment FINAL"
                    " WHERE organization_id = {oid:String} AND is_deleted = 0"
                    " AND event_date BETWEEN {dfrom:Date} AND {dto:Date}" + scope
                )
                for adj_r in self.ch.query(
                    adj_sql, parameters={**params, "dfrom": start, "dto": stop}
                ).named_results():
                    a_day = str(adj_r["event_date"])[:10]
                    a_mp = str(adj_r.get("marketplace") or "")
                    a_aid = str(adj_r.get("account_id") or "")
                    a_pid = str(adj_r.get("product_id") or "").strip()
                    a_kind = str(adj_r.get("kind") or "")
                    if a_kind == "external_ad":
                        ext_v = Decimal(str(adj_r.get("total_amount_rub") or 0))
                        rev_v = Decimal(0)
                        extra_v = Decimal(0)
                    elif a_kind == "self_buyout":
                        q_v = Decimal(str(adj_r.get("qty") or 0))
                        unit_v = Decimal(str(adj_r.get("unit_buyout_rub") or 0))
                        extra_v = Decimal(str(adj_r.get("extra_cost_rub") or 0))
                        tot_v = Decimal(str(adj_r.get("total_amount_rub") or 0))
                        rev_v = q_v * unit_v
                        if extra_v == Decimal(0) and tot_v > rev_v:
                            extra_v = tot_v - rev_v
                        ext_v = Decimal(0)
                    else:
                        continue

                    if allowed_models:
                        if a_mp == "ym":
                            in_scope = ym_allowed_aids is not None and a_aid in ym_allowed_aids
                        else:
                            in_scope = (
                                allowed_sku_keys is not None
                                and (a_mp, a_aid, a_pid) in allowed_sku_keys
                            )
                        if not in_scope:
                            excluded_unattributed -= ext_v + extra_v
                            continue

                    daily_ext_ad[a_day] += ext_v
                    daily_buyout_rev[a_day] += rev_v
                    daily_buyout_extra[a_day] += extra_v
            except Exception:
                LOGGER.debug("daily_pnl_sku_adjustments_skipped", organization_id=self.org)

        requested_day_strs = [
            (start + timedelta(days=i)).isoformat() for i in range((stop - start).days + 1)
        ]
        covered_in_period = sorted(d for d in requested_day_strs if d in fin_days)
        missing_in_period = [d for d in requested_day_strs if d not in fin_days]
        missing_account_fin_keys = sorted(k for k in sales_keys if k not in fin_keys)
        total_fin_rev = sum(
            (rows[(d, mp, aid)]["revenue"] for d in requested_day_strs for mp, aid in accounts),
            Decimal(0),
        )
        total_fin_net = sum(
            (rows[(d, mp, aid)]["net_accrued"] for d in requested_day_strs for mp, aid in accounts),
            Decimal(0),
        )

        finance_status = "complete"
        last_finance_report_at: str | None = covered_in_period[-1] if covered_in_period else None
        finance_error_message: str | None = None
        if not covered_in_period or (
            total_fin_rev == Decimal(0)
            and total_fin_net == Decimal(0)
            and total_sales_revenue > Decimal(0)
        ):
            finance_status = "missing"
        elif missing_in_period or missing_account_fin_keys or cis_lookup_failed:
            finance_status = "partial"

        if finance_status != "complete":
            mp_task_specs = (
                (
                    "ym",
                    "tasks.ym_collect.ym_finance",
                    "Финансовый отчёт Яндекс Маркета ожидает лимита API (HTTP 420); "
                    "расчёт прибыли отложен до дозагрузки.",
                    "Ошибка загрузки финансового отчёта Яндекс Маркета.",
                ),
                (
                    "wb",
                    "tasks.wb_collect.wb_finance",
                    "Финансовый отчёт реализации Wildberries (reportDetailByPeriod) ожидает "
                    "лимита API (HTTP 429); расчёт прибыли отложен до дозагрузки.",
                    "Ошибка загрузки финансового отчёта Wildberries.",
                ),
                (
                    "ozon",
                    "tasks.ozon_collect.ozon_finance",
                    "Финансовый отчёт Ozon ожидает лимита API (HTTP 429); "
                    "расчёт прибыли отложен до дозагрузки.",
                    "Ошибка загрузки финансового отчёта Ozon.",
                ),
            )
            active_mps = {mp for mp, _ in accounts}
            rate_msgs: list[str] = []
            fail_msgs: list[str] = []
            from common.task_runs import query_scoped_task_runs

            for mp_code, task_prefix, rl_msg, def_fail_msg in mp_task_specs:
                if mp_code not in active_mps:
                    continue
                mp_accounts = [(m, a) for m, a in accounts if m == mp_code]
                try:
                    scoped_runs = query_scoped_task_runs(
                        self.ch,
                        allowed_accounts=mp_accounts,
                        task_prefix=task_prefix,
                        limit=50,
                        allow_unscoped_legacy=True,
                    )
                    if scoped_runs:
                        r0 = scoped_runs[0]
                        r_status = str(r0.get("status") or "")
                        r_finished = r0.get("finished_at")
                        r_msg = r0.get("message")
                        if r_status in {"rate_limited", "partial"}:
                            finance_status = r_status
                            rate_msgs.append(rl_msg)
                        elif r_status == "failed":
                            fail_msgs.append(str(r_msg or def_fail_msg))
                        if r_finished and last_finance_report_at is None:
                            last_finance_report_at = str(r_finished)
                except Exception:
                    pass
            if rate_msgs:
                finance_error_message = " ".join(rate_msgs)
            elif fail_msgs:
                finance_error_message = " ".join(fail_msgs)
        if (
            finance_status == "missing"
            and not finance_error_message
            and total_sales_revenue > Decimal(0)
        ):
            finance_error_message = (
                "Финансовый отчёт за выбранный период не загружен. "
                "Показаны данные продаж; расчёт прибыли отложен до загрузки отчёта."
            )

        daily_loan_interest: dict[str, Decimal] = defaultdict(Decimal)
        excluded_loan_interest = Decimal(0)
        is_filtered_for_loans = bool(marketplace or account_id or allowed_models)
        try:
            loan_rows = list(
                self.ch.query(
                    "SELECT instrument_id, principal_rub, received_date, term_months,"
                    " annual_rate_pct, repayment_type"
                    " FROM dim_financing_instrument FINAL"
                    " WHERE organization_id = {oid:String} AND is_deleted = 0"
                    " AND status = 'active'",
                    parameters={"oid": self.org},
                ).named_results()
            )
        except Exception:
            loan_rows = []
        for lr in loan_rows:
            try:
                rec_raw = lr.get("received_date")
                if rec_raw is None:
                    continue
                rec_date = (
                    rec_raw if isinstance(rec_raw, date) else date.fromisoformat(str(rec_raw)[:10])
                )
                principal = Decimal(str(lr.get("principal_rub") or 0))
                term_months = int(lr.get("term_months") or 0)
                annual_rate = Decimal(str(lr.get("annual_rate_pct") or 0))
                rep_type = str(lr.get("repayment_type") or "annuity").strip().lower()
                if (
                    principal <= Decimal(0)
                    or term_months < 1
                    or annual_rate < Decimal(0)
                    or rep_type not in ("bullet_end", "annuity", "differentiated")
                ):
                    continue
                sched = build_repayment_schedule(
                    principal_rub=principal,
                    received_date=rec_date,
                    term_months=term_months,
                    annual_rate_pct=annual_rate,
                    repayment_type=rep_type,  # type: ignore[arg-type]
                )
                for inst in sched:
                    if start <= inst.due_date <= stop and inst.interest_payment_rub > Decimal(0):
                        if is_filtered_for_loans:
                            excluded_loan_interest += inst.interest_payment_rub
                        else:
                            daily_loan_interest[inst.due_date.isoformat()] += (
                                inst.interest_payment_rub
                            )
            except Exception:
                continue

        for i in range((stop - start).days + 1):
            day = (start + timedelta(days=i)).isoformat()
            parts = [rows[(day, mp, aid)] for mp, aid in accounts]
            result: dict[str, Any] = {
                k: sum((r[k] for r in parts), Decimal(0))
                for k in (
                    "revenue",
                    "net_accrued",
                    "cogs",
                    "ads",
                    "ads_in_accrued",
                    "buyer",
                    "tax",
                    "qty",
                )
            }
            result["external"] = external[day] if accounts else Decimal(0)
            ads_in_accrued = min(result["ads_in_accrued"], result["ads"])
            ads_unaccounted = max(Decimal(0), result["ads"] - ads_in_accrued)
            result["ads_in_accrued_rub"] = ads_in_accrued
            result["ads_unaccounted_rub"] = ads_unaccounted
            day_sales_keys = [k for k in sales_keys if k[0] == day]
            day_has_finance = (
                day in fin_days
                and all(k in fin_keys for k in day_sales_keys)
                and not (
                    result["revenue"] == Decimal(0)
                    and result["net_accrued"] == Decimal(0)
                    and total_sales_revenue > Decimal(0)
                )
            )
            ext_ad = daily_ext_ad[day]
            buyout_rev = daily_buyout_rev[day]
            buyout_extra = daily_buyout_extra[day]
            loan_int = daily_loan_interest[day]
            if day_has_finance or (result["cogs"] == Decimal(0) and result["qty"] == Decimal(0)):
                # net_accrued already deducts ads_in_accrued; add back for gross,
                # subtract only ads_unaccounted for operating so ads are counted once.
                result["gross_profit_rub"] = result["net_accrued"] - result["cogs"] + ads_in_accrued
                result["operating_profit_rub"] = (
                    result["net_accrued"]
                    - result["cogs"]
                    - ads_unaccounted
                    - result["external"]
                    - ext_ad
                    - buyout_extra
                )
                result["before_tax"] = result["operating_profit_rub"] - loan_int
                result["profit"] = result["before_tax"] - result["tax"]
            else:
                result["gross_profit_rub"] = None
                result["operating_profit_rub"] = None
                result["before_tax"] = None
                result["profit"] = None

            result["external_ad_rub"] = ext_ad
            result["self_buyout_revenue_rub"] = buyout_rev
            result["self_buyout_extra_cost_rub"] = buyout_extra
            result["loan_interest_rub"] = loan_int
            result["organic_revenue_rub"] = result["revenue"] - buyout_rev
            result["total_ad_spend_rub"] = result["ads"] + ext_ad
            result["total_drr_pct"] = (
                (
                    result["total_ad_spend_rub"] / result["organic_revenue_rub"] * Decimal("100")
                ).quantize(CENT, rounding=ROUND_HALF_UP)
                if result["organic_revenue_rub"] > Decimal(0)
                else None
            )
            result["missing_costs"] = sum(r["missing_costs"] for r in parts)
            result["stock"] = stocks.get(day, {}).get("stock")
            result["stock_cost"] = stocks.get(day, {}).get("stock_cost")
            active = [
                r
                for r in parts
                if any(r[k] for k in ("revenue", "buyer", "net_accrued", "cogs", "ads", "tax"))
            ]
            result["tax_status"] = (
                "estimated"
                if any(r["tax_status"] == "estimated" for r in active)
                else (
                    "allocated_report"
                    if active and all(r["tax_status"] == "allocated_report" for r in active)
                    else "disabled"
                )
            )
            items.append(
                dict(
                    day=day,
                    **{k: float(v) if isinstance(v, Decimal) else v for k, v in result.items()},
                )
            )

        has_data = any(
            (item.get("revenue") or 0) > 0
            or (item.get("qty") or 0) > 0
            or (item.get("cogs") or 0) > 0
            or (item.get("external") or 0) > 0
            or (item.get("external_ad_rub") or 0) > 0
            or (item.get("self_buyout_extra_cost_rub") or 0) > 0
            or (item.get("self_buyout_revenue_rub") or 0) > 0
            or (item.get("loan_interest_rub") or 0) > 0
            or (item.get("profit") or 0) != 0
            for item in items
        )
        profit_available = finance_status == "complete" and any(
            item.get("profit") is not None for item in items
        )
        tax_enabled = any(item.get("tax_status") != "disabled" for item in items)
        commission_and_fees = (
            float(total_sales_revenue - total_returns_amount - total_fin_net)
            if finance_status == "complete"
            else float(total_sales_revenue - total_returns_amount - total_payout_after_comm)
        )

        return dict(
            items=items,
            has_data=has_data,
            profit_available=profit_available,
            fulfillment_model=fulfillment_model,
            cogs_method=resolved_cogs_method,
            excluded_unattributed_rub=float(excluded_unattributed),
            excluded_loan_interest_rub=float(excluded_loan_interest),
            finance_status=finance_status,
            last_finance_report_at=last_finance_report_at,
            finance_error_message=finance_error_message,
            finance_covered_days=len(covered_in_period),
            finance_missing_days=len(missing_in_period),
            ads_status="loaded" if ads_loaded else "missing",
            sales_revenue=float(total_sales_revenue),
            returns_amount=float(total_returns_amount),
            payout_after_commission=float(total_payout_after_comm),
            reconciliation_bridge={
                "sales_gross_rub": float(total_sales_revenue),
                "returns_rub": float(total_returns_amount),
                "commission_and_fees_rub": commission_and_fees,
                "net_accrued_rub": (float(total_fin_net) if finance_status == "complete" else None),
            },
            tax_enabled=tax_enabled,
            notes=[
                (
                    "Внешние расходы с датой учитываются целиком в указанный день. "
                    "Старые расходы без даты распределены поровну по календарным дням месяца; "
                    "при фильтре кабинета учитываются общие расходы организации."
                ),
                (
                    "Налог по ценам покупателя за вычетом возвратов; после полного отчёта "
                    "месячный налог распределяется по дневной базе. "
                    "Остатки — последний снимок на выбранную дату."
                ),
                *dict.fromkeys(warnings),
            ],
        )

    def _apply_cogs_method(
        self,
        rows: dict[tuple[str, str, str], dict[str, Any]],
        *,
        accounts: list[tuple[str, str]],
        first: date,
        last: date,
        method: CogsMethod,
        allowed_models: tuple[str, ...] = (),
    ) -> None:
        if method == "flat" or not accounts:
            return
        lots = SupplyBatchService(self.ch, self.org).load_lots_for_period(last)
        if not lots:
            return

        # FIN-04: replay FIFO/WA chronologically from min(batch_date) so COGS is
        # invariant to date_from; only apply deltas for events inside [first, last].
        replay_start = min(first, min(lot.batch_date for lot in lots))
        params: dict[str, Any] = {
            "oid": self.org,
            "start": replay_start,
            "stop": last,
            "accounts": accounts,
        }
        model_filter = ""
        if allowed_models:
            model_filter = " AND s.fulfillment_model IN {allowed_models:Array(String)}"
            params["allowed_models"] = list(allowed_models)

        prod_offers: dict[tuple[str, str, str], str] = {}
        try:
            for pr in self.ch.query(
                "SELECT marketplace, account_id, toString(product_id) AS pid, offer_id"
                " FROM dim_product FINAL"
                " WHERE (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}",
                parameters=params,
            ).named_results():
                off_s = str(pr.get("offer_id") or "").strip()
                if off_s:
                    prod_offers[(str(pr["marketplace"]), str(pr["account_id"]), str(pr["pid"]))] = (
                        off_s
                    )
        except Exception:
            pass

        dim_offer_costs: dict[str, Decimal] = {}
        try:
            for cr in self.ch.query(
                "SELECT offer_id, cost_price_rub FROM dim_offer_cost FINAL"
                " WHERE organization_id = {oid:String}",
                parameters=params,
            ).named_results():
                if cr.get("cost_price_rub") is not None:
                    dim_offer_costs[str(cr["offer_id"]).strip()] = Decimal(
                        str(cr["cost_price_rub"])
                    )
        except Exception:
            pass

        sales_rows: list[dict[str, Any]] = []
        try:
            sales_rows = list(
                self.ch.query(
                    "SELECT s.day AS day, s.marketplace AS marketplace, s.account_id AS account_id,"
                    " toString(s.product_id) AS product_id,"
                    " ifNull(s.offer_id, '') AS offer_id,"
                    " ifNull(toString(s.order_id), '') AS order_id,"
                    " s.is_return AS is_return, s.qty AS qty,"
                    " if(ifNull(oc.cost_price_rub, 0) > 0, oc.cost_price_rub,"
                    "    if({oid:String} = 'default', ifNull(c.cost_price_rub, 0), 0)) AS flat_cost"
                    " FROM stg_sales AS s FINAL"
                    " LEFT JOIN dim_product_cost AS c FINAL"
                    "   ON s.marketplace = c.marketplace AND s.product_id = toString(c.product_id)"
                    " LEFT JOIN v_offer_cost AS oc"
                    "   ON s.marketplace = oc.marketplace AND s.account_id = oc.account_id"
                    "   AND s.product_id = oc.product_id"
                    " WHERE s.day BETWEEN {start:Date} AND {stop:Date}"
                    "   AND (s.marketplace, s.account_id)"
                    " IN {accounts:Array(Tuple(String, String))}"
                    f"{model_filter}",
                    parameters=params,
                ).named_results()
            )
        except Exception:
            sales_rows = []

        events_with_keys: list[tuple[Any, InventoryEvent]] = []
        flat_costs_by_key: dict[Any, Decimal | None] = {}
        flat_totals_by_key: dict[Any, Decimal] = defaultdict(lambda: Decimal(0))

        for sr in sales_rows:
            mp_s = str(sr["marketplace"])
            aid_s = str(sr["account_id"])
            pid_s = str(sr.get("product_id") or "").strip()
            off_s = str(sr.get("offer_id") or "").strip() or prod_offers.get(
                (mp_s, aid_s, pid_s), ""
            )
            ev_d_raw = sr["day"]
            ev_d = (
                ev_d_raw if isinstance(ev_d_raw, date) else date.fromisoformat(str(ev_d_raw)[:10])
            )
            day_str = ev_d.isoformat()
            q_raw = Decimal(str(sr.get("qty") or 0))
            if q_raw == Decimal(0):
                continue
            is_ret = int(sr.get("is_return") or 0) == 1 or q_raw < Decimal(0)
            q_abs = abs(q_raw)
            signed_q = -q_abs if is_ret else q_abs
            flat_c = Decimal(str(sr.get("flat_cost") or 0))
            if flat_c <= Decimal(0) and off_s in dim_offer_costs:
                flat_c = dim_offer_costs[off_s]
            key = (day_str, mp_s, aid_s, off_s or pid_s)
            flat_costs_by_key[key] = flat_c
            flat_totals_by_key[key] += signed_q * flat_c
            events_with_keys.append(
                (
                    key,
                    InventoryEvent(
                        event_date=ev_d,
                        marketplace=mp_s,
                        account_id=aid_s,
                        product_id=pid_s,
                        offer_id=off_s,
                        qty=q_abs,
                        is_return=is_ret,
                        order_id=str(sr.get("order_id") or ""),
                    ),
                )
            )

        if not allowed_models:
            for mp_c, aid_c in accounts:
                if mp_c != "ozon":
                    continue
                try:
                    snaps = list(
                        self.ch.query(
                            "SELECT day, posting_number, sku, offer_id, quantity, payload"
                            " FROM raw_ozon_cis_buyouts FINAL"
                            " WHERE account_id = {aid:String}"
                            " AND day BETWEEN {start:Date} AND {stop:Date}",
                            parameters={"aid": aid_c, "start": replay_start, "stop": last},
                        ).named_results()
                    )
                except Exception:
                    snaps = []
                if not snaps:
                    continue
                cis_items: list[dict[str, Any]] = []
                for sn in snaps:
                    sn_d = sn["day"]
                    ev_d = sn_d if isinstance(sn_d, date) else date.fromisoformat(str(sn_d)[:10])
                    raw_pl = sn.get("payload")
                    if raw_pl and isinstance(raw_pl, str) and raw_pl.strip().startswith("{"):
                        try:
                            for parsed in parse_buyouts(json.loads(raw_pl, parse_float=Decimal)):
                                cis_items.append({**parsed, "day": ev_d})
                            continue
                        except Exception:
                            pass
                    if sn.get("posting_number") and sn.get("sku"):
                        cis_items.append(
                            {
                                "day": ev_d,
                                "posting_number": str(sn["posting_number"]),
                                "sku": str(sn["sku"]),
                                "offer_id": str(sn.get("offer_id") or ""),
                                "quantity": Decimal(str(sn.get("quantity") or 1)),
                            }
                        )
                if not cis_items:
                    continue
                postings = sorted(
                    {str(c["posting_number"]) for c in cis_items if c.get("posting_number")}
                )
                already_dom: set[str] = set()
                if postings:
                    try:
                        found = self.ch.query(
                            "SELECT DISTINCT JSONExtractString(payload, 'unit_number')"
                            " FROM raw_ozon_finance_ops FINAL"
                            " WHERE account_id = {aid:String} AND source = 'accrual_by_day'"
                            " AND JSONExtractString(payload, 'accrued_category') = 'POSTING'"
                            " AND JSONExtractString(payload, 'unit_number')"
                            " IN {postings:Array(String)}",
                            parameters={"aid": aid_c, "postings": postings},
                        ).result_rows
                        already_dom = {str(r[0]) for r in found if r[0]}
                    except Exception:
                        pass
                seen_cis: set[tuple[str, str]] = set()
                for c in cis_items:
                    post_s = str(c["posting_number"])
                    sku_s = str(c["sku"])
                    if post_s in already_dom or (post_s, sku_s) in seen_cis:
                        continue
                    seen_cis.add((post_s, sku_s))
                    off_s = str(c.get("offer_id") or "").strip() or prod_offers.get(
                        ("ozon", aid_c, sku_s), ""
                    )
                    ev_d = c["day"]
                    day_str = ev_d.isoformat()
                    q_c = Decimal(str(c["quantity"]))
                    flat_c = dim_offer_costs.get(off_s, Decimal(0))
                    key = (day_str, "ozon", aid_c, off_s or sku_s)
                    flat_costs_by_key.setdefault(key, flat_c)
                    flat_totals_by_key[key] += q_c * flat_c
                    events_with_keys.append(
                        (
                            key,
                            InventoryEvent(
                                event_date=ev_d,
                                marketplace="ozon",
                                account_id=aid_c,
                                product_id=sku_s,
                                offer_id=off_s,
                                qty=abs(q_c),
                                is_return=(q_c < Decimal(0)),
                                order_id=post_s,
                            ),
                        )
                    )

        if not events_with_keys:
            return

        resolved_map = resolve_cogs_multi_sku(
            events_with_keys,
            lots,
            method=method,
            flat_unit_costs=flat_costs_by_key,
        )
        first_iso = first.isoformat()
        last_iso = last.isoformat()
        for key, res in resolved_map.items():
            if res.total_cogs_rub is None:
                continue
            day_str, mp_s, aid_s, _ = key
            if not (first_iso <= day_str <= last_iso):
                continue
            delta = flat_totals_by_key[key] - res.total_cogs_rub
            if delta != Decimal(0):
                rows[(day_str, mp_s, aid_s)]["cogs"] -= delta
