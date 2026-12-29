"""High-performance O(N + S) article-level unit economics engine and accrual reader.

Key architectural invariants:
1. Composite key ``ArticleKey = tuple[str, str]`` -> ``(account_id, sku)`` prevents
   cross-account SKU collisions (Copilot #8).
2. Accrual line items return their exact monetary delta in O(1) without re-scanning
   the SKU dictionary on every operation, reducing complexity from O(N * S) to O(N + S)
   (Copilot #18).
3. Taxes are allocated strictly within the account(s) they belong to (Copilot #10),
   preserving the upstream tax status ('realization' | 'estimated' | 'disabled')
   (Copilot #11).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from .decimal_utils import round_half_away_from_zero

ZERO = Decimal(0)
CENT = Decimal("0.01")
EXPENSES = (
    "delivery",
    "partners",
    "promotion",
    "fbo",
    "other_services",
    "compensation",
    "other_accruals",
    "marketing",
    "acquiring",
    "logistics",
    "reverse_logistics",
    "storage",
    "cross_docking",
)
MARKETING = {
    3,
    4,
    5,
    19,
    23,
    31,
    33,
    41,
    47,
    48,
    49,
    50,
    54,
    55,
    61,
    70,
    75,
    80,
    87,
    95,
    96,
    116,
    130,
}
DELIVERY = {
    2,
    6,
    9,
    28,
    29,
    30,
    32,
    40,
    45,
    53,
    59,
    62,
    64,
    65,
    67,
    71,
    73,
    98,
    99,
    100,
    110,
    111,
    112,
    113,
    114,
    115,
    120,
    121,
    124,
}
PARTNERS = {1, 13, 16, 17, 42, 43, 44, 56, 63, 66, 68, 97, 106, 107, 108, 109, 122, 123}
FBO = {12, 21, 46, 58, 60, 77, 78, 79, 101, 102, 103, 131, 132, 133, 134, 135}
COMPENSATION = {10, 25, 81, 104}


def number(value: Any) -> Decimal:
    if isinstance(value, dict):
        value = value.get("amount")
    if value is None:
        return ZERO
    val_str = str(value).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        result = Decimal(val_str)
    except Exception as exc:
        raise ValueError(f"Invalid decimal value: {value}") from exc
    if not result.is_finite():
        raise ValueError("Non-finite financial amount")
    return result


def ozon_finance_regime(order_created_at: Any) -> str:
    """The December fee cutover applies to the ORIGINAL order, not its accrual day."""
    if not order_created_at:
        return "unknown"
    try:
        dt = datetime.fromisoformat(str(order_created_at).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return "unknown"
        local = dt.astimezone(ZoneInfo("Europe/Moscow"))
    except ValueError, TypeError:
        return "unknown"
    return "net_fee" if local >= datetime(2026, 12, 1, tzinfo=local.tzinfo) else "points"


# Ozon /v1/finance/accrual/types, checked against actual seller data on 2026-12-28.
# Map only observed and understood types; new IDs remain visible as unclassified.
_OZON_VERIFIED_IDS = {
    1: ("Acquiring", "acquiring"),
    3: ("BrandCommission", "marketing"),
    17: ("Drop-Off Agent", "partners"),
    25: ("ItemCompensation", "compensation"),
    29: ("LastMileCourier", "partners"),
    32: ("Logistic", "logistics"),
    38: ("PackageCost", "other_services"),
    39: ("PackingFee", "partners"),
    41: ("PayPerClick", "marketing"),
    45: ("PickUpPointReturnAcceptance", "partners"),
    46: ("Placements", "storage"),
    52: ("PremiumSubscription", "other_services"),
    54: ("Promotion", "marketing"),
    57: ("RealizationReportCorrection", "other_services"),
    59: ("ReturnFlowLogistic", "reverse_logistics"),
    79: ("TemporaryPlacementsAgent", "partners"),
    92: ("DefectFineComplaint", "other_services"),
    93: ("DefectFineErrors", "other_services"),
    94: ("DefectFineShipmentDelayRate", "other_services"),
    98: ("DeliveryToHandoverPlaceByOzon", "delivery"),
    127: ("AnalyticsPlus", "other_services"),
    139: ("PenaltyFeeShipmentTimeExceeded", "other_services"),
    142: ("CourierDeliveryReinvoice", "partners"),
    143: ("CourierDeliveryReinvoiceReturn", "partners"),
}


def ozon_fee_label(fee: Mapping[str, Any], payload: Mapping[str, Any]) -> tuple[str, str]:
    """Use source labels/type dictionaries, never POSTING/ITEM as a fee name."""
    type_id = str(fee.get("type_id") or "")
    dictionary = payload.get("_bormostats_accrual_type_names") or {}
    if isinstance(dictionary, Mapping) and dictionary.get(type_id):
        return str(dictionary[type_id]), "official_id_dictionary"
    explicit = str(fee.get("type_name") or fee.get("name") or fee.get("title") or "").strip()
    if explicit:
        return explicit, "fee_payload"
    # The collector labels a single-type accrual in the normalized type column.
    normalized = str(payload.get("_bormostats_operation_type") or "").strip()
    if (
        normalized
        and normalized.lower()
        not in {"posting", "item", "non_item", "container_fees", "unspecified"}
        and not normalized.startswith("accrual_type_")
    ):
        return normalized, "normalized_accrual"
    if type_id.isdigit() and int(type_id) in _OZON_VERIFIED_IDS:
        return _OZON_VERIFIED_IDS[int(type_id)][0], "verified_id_catalog"
    return (
        f"Тип начисления Ozon {type_id}" if type_id else "Неизвестный тип начисления Ozon"
    ), "id_only"


def ozon_fee_name(fee: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    return ozon_fee_label(fee, payload)[0]


# Exact labels from the Ozon accrual dictionary and the saved seller accrual export.
# Generic keyword guesses are unsafe (e.g. "Потеря по вине Ozon в логистике"
# is compensation, not logistics). Unrecognized labels use the legacy ID table.
_OZON_FEE_LABELS = {
    "acquiring": ["Acquiring", "Эквайринг"],
    "logistics": ["Logistics", "Логистика", "Магистраль"],
    "reverse_logistics": ["ReverseLogistics", "ReturnLogistic", "Обратная логистика"],
    "cross_docking": ["CrossDock", "CrossDocking", "Кросс-докинг"],
    "storage": ["Storage", "Хранение", "Размещение на складе", "ProductPlacementInOzonWarehouses"],
    "marketing": [
        "PayPerClick",
        "PayPerOrder",
        "Promotion",
        "Оплата за клик",
        "Продвижение с оплатой за заказ",
        "Продвижение бренда",
        "Продвижение в поиске",
        "BrandPromotion",
    ],
    "delivery": ["Доставка до места выдачи силами Ozon", "DeliveryToHandoverPlaceByOzon"],
    "partners": [
        "Доставка до места выдачи",
        "Доставка отправления до СЦ партнёрами",
        "Доставка возврата до СЦ партнёрами",
        "Временное размещение товара партнерами",
        "Обработка отправления Drop-off партнёрами (ППЗ)",
        "Обработка отправления Drop-off партнёрами (ПВЗ)",
        "Обработка возвратов, отмен и невыкупов партнёрами",
        "Упаковка товара партнёрами",
    ],
    "compensation": ["Потеря по вине Ozon в логистике"],
    "other_services": [
        "Пересчёт стоимости услуг",
        "ServiceCostRecalculation",
        "Аналитика Plus",
        "Подписка Premium Plus",
        "Сбор за увеличенное время на отгрузку",  # noqa: RUF001
        "Отгрузка в нерекомендованный слот",
        "Жалобы покупателей: привезли не тот товар",
        "Превышение индекса ошибок: просроченная отгрузка",
        "Превышение индекса ошибок: отмена",
        "Обеспечение материалами для упаковки товара",
    ],
}


def _ozon_label_key(value: str) -> str:
    return "".join(c for c in value.casefold().replace("ё", "е") if c.isalnum())


_OZON_EXACT_CATEGORIES = {
    _ozon_label_key(name): cat for cat, labels in _OZON_FEE_LABELS.items() for name in labels
}
_OZON_EXACT_CATEGORIES.update(
    {_ozon_label_key(name): cat for name, cat in _OZON_VERIFIED_IDS.values()}
)
# Older normalized rows used this label for ID 143 too; both are partner invoices.


def ozon_category_rule(type_id: Any, type_name: str = "") -> tuple[str, str]:
    """Use a resolved exact Ozon label, then a legacy ID rule; no silent fuzzy guesses."""
    exact = _OZON_EXACT_CATEGORIES.get(_ozon_label_key(type_name))
    if exact:
        return exact, "exact_label"
    try:
        n = int(type_id or 0)
    except ValueError, TypeError:
        n = 0
    if n in _OZON_VERIFIED_IDS and (not type_name or type_name.startswith("Тип начисления Ozon")):
        return _OZON_VERIFIED_IDS[n][1], "verified_id"
    if n == 1:
        return "acquiring", "legacy_id"
    for ids, cat in (
        (MARKETING, "marketing"),
        (DELIVERY, "delivery"),
        (PARTNERS, "partners"),
        (FBO, "fbo"),
        (COMPENSATION, "compensation"),
    ):
        if n in ids:
            return cat, "legacy_id"
    return "other_services", "unclassified"


def category(type_id: Any, type_name: str = "") -> str:
    return ozon_category_rule(type_id, type_name)[0]


def metric_row(values: Mapping[str, Any]) -> dict[str, Any]:
    """All unit averages and ratios use the totals; never average article percentages."""
    r = dict(values)
    cis_q = r.get("cis_qty", r.get("sales_cis", ZERO)) or ZERO
    qty = r.get("sales_qty", ZERO) + r.get("returns_qty", ZERO) + cis_q
    r["qty"] = qty
    r["divisor_q"] = qty
    r["mp_cost"] = sum(r.get(k, ZERO) for k in EXPENSES if k != "marketing")
    eaeu_net = r.get("eaeu_net", ZERO) or ZERO
    r["eaeu_net"] = eaeu_net
    r["direct_accruals_f"] = (
        r["direct_accruals_f"]
        if r.get("direct_accruals_f") is not None
        else r.get("revenue", ZERO) - r.get("commission", ZERO) - r["mp_cost"]
    )
    r["recalculation_in_f"] = r.get("recalculation_in_f", ZERO) or ZERO
    r["ad_direct_in_f"] = r.get("ad_direct_in_f", ZERO) or ZERO
    mkt_val = r.get("marketing", ZERO) or ZERO
    ext_ad = r.get("external_ad_rub", ZERO) or ZERO
    buyout_qty = r.get("self_buyout_qty", ZERO) or ZERO
    buyout_rev = r.get("self_buyout_revenue_rub", ZERO) or ZERO
    buyout_extra = r.get("self_buyout_extra_cost_rub", ZERO) or ZERO
    r["external_ad_rub"] = ext_ad
    r["self_buyout_qty"] = buyout_qty
    r["self_buyout_revenue_rub"] = buyout_rev
    r["self_buyout_extra_cost_rub"] = buyout_extra
    rev_val = r.get("revenue", ZERO)
    rf_only = bool(r.get("revenue_excludes_eaeu"))
    margin_base = None if rev_val is None else rev_val + (eaeu_net if rf_only else ZERO)
    r["margin_revenue_base"] = margin_base
    r["margin_revenue_basis"] = "Выручка без ЕАЭС + ЕАЭС нетто" if rf_only else "Выручка"
    r["organic_revenue_rub"] = None if margin_base is None else (margin_base - buyout_rev)
    r["total_ad_spend_rub"] = mkt_val + r["ad_direct_in_f"] + ext_ad
    r["total_drr_pct"] = (
        (r["total_ad_spend_rub"] / r["organic_revenue_rub"]) * Decimal("100")
        if r["organic_revenue_rub"] is not None and r["organic_revenue_rub"] > ZERO
        else None
    )
    ad_tr = r.get("ad_transferred")
    r["ad_transferred"] = ad_tr if ad_tr not in (None, ZERO) or mkt_val == ZERO else -mkt_val
    r["net_accrued"] = r.get("revenue", ZERO) - r.get("commission", ZERO) - r["mp_cost"] + eaeu_net
    r["operating"] = (
        None
        if r.get("cogs") is None
        else r["net_accrued"] - r["cogs"] - mkt_val - ext_ad - buyout_extra
    )
    r["profit"] = (
        None
        if r["operating"] is None or r.get("tax") is None or r.get("external") is None
        else r["operating"] - r["external"] - r["tax"]
    )
    r["profit_p"] = r["profit"]
    money_keys = (
        "revenue",
        "buyer_revenue",
        "commission",
        "net_accrued",
        "cogs",
        "mp_cost",
        *EXPENSES,
        "operating",
        "external",
        "tax",
        "profit",
    )
    for key in money_keys:
        value = r.get(key)
        # A v2 EAEU receipt is net and is kept out of the domestic revenue/commission.
        rf_field = rf_only and key in ("revenue", "buyer_revenue", "commission")
        qty_base = qty - cis_q if rf_field else qty
        pct_base = rev_val if rf_field else margin_base
        r[key + "_unit"] = value / qty_base if value is not None and qty_base > 0 else None
        r[key + "_pct"] = (
            value / pct_base
            if value is not None and pct_base is not None and pct_base > ZERO
            else None
        )
    unit_profit = (
        round_half_away_from_zero(r["profit"] / qty)
        if r["profit"] is not None and qty > 0
        else None
    )
    r["profit_unit"] = unit_profit
    r["profit_per_unit"] = unit_profit
    r["roi"] = (
        r["profit"] / r["cogs"]
        if r["profit"] is not None and r.get("cogs") and r["cogs"] > 0
        else None
    )
    return r


class AccrualEconomics:
    """Incremental O(N + S) reader for signed Ozon accrual payloads."""

    def __init__(
        self,
        calc_version: str = "v2",
        *,
        collect_operations: bool = False,
    ) -> None:
        self.calc_version = calc_version
        self.collect_operations = collect_operations
        self.rows: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
        self.pool: dict[str, Decimal] = defaultdict(lambda: ZERO)
        self.raw_total: Decimal = ZERO
        self.operations: int = 0
        self.sale_days: dict[str, dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        self.campaign_charges: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        self.campaign_charges_by_id: dict[str, Decimal] = defaultdict(lambda: ZERO)
        self.cpo_charges: dict[str, list[tuple[str, str, Decimal]]] = defaultdict(list)
        self.cpo_finance_units: set[str] = set()
        self.cpo_reconciliation: dict[str, Any] = {}
        self.domestic_sales: dict[tuple[str, str], dict[str, Any]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        self.buyout_receipts: Decimal = ZERO
        self.buyout_overlap_count: int = 0
        self.cis_sale_days: dict[str, dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        self.seen_buyouts: dict[tuple[str, str], dict[str, Any]] = {}
        self.buyout_conflicts: set[tuple[str, str]] = set()
        self.buyout_events: list[tuple[str, str, str, Decimal]] = []
        self._running_net: Decimal = ZERO
        self.missing_buyer_skus: set[str] = set()
        self.ozon_finance_regimes: dict[str, set[str]] = defaultdict(set)
        self.ozon_fee_classification: dict[tuple[str, str, str, str, str], list[Decimal]] = {}
        self.warnings: list[str] = []
        self.operation_log: list[dict[str, Any]] = []
        self.ad_pool_original: Decimal = ZERO
        self.ad_allocated_to_skus: Decimal = ZERO
        self.ad_discrepancy: Decimal = ZERO
        self.ad_allocation_status: str = "unallocated"
        self.ad_reconciliation: dict[str, Any] = {}
        self.sale_events: list[tuple[str, str, str, Decimal]] = []
        self.return_events: list[tuple[str, str, str, Decimal]] = []
        self.currencies: set[str] = set()
        self.offer_to_skus: dict[str, set[str]] = defaultdict(set)

    def _log_op(
        self,
        *,
        source: str,
        day: str,
        operation_id: str,
        operation_type: str,
        sku: str,
        offer_id: str,
        qty_contribution: int,
        amount: Decimal,
        bucket: str,
        currency: str = "RUB",
        order_id: str = "",
        item_id: str = "",
        event_pk: str = "",
        order_status: str = "",
        storno_ref: str = "",
        participates_in_profit: bool = True,
        binding_basis: str = "",
        order_created_at: str = "",
        finance_regime: str = "",
        fee_type_id: str = "",
        fee_label_source: str = "",
    ) -> None:
        if not self.collect_operations:
            return
        self.operation_log.append(
            {
                "source": source,
                "day": day,
                "operation_id": operation_id,
                "operation_type": operation_type,
                "sku": sku or "unallocated",
                "offer_id": offer_id,
                "qty_contribution": qty_contribution,
                "amount": amount,
                "sign": "+" if amount > 0 else ("-" if amount < 0 else "0"),
                "bucket": bucket,
                "currency": currency,
                "order_id": order_id,
                "item_id": item_id,
                "event_pk": event_pk,
                "order_status": order_status,
                "storno_ref": storno_ref,
                "participates_in_profit": participates_in_profit,
                "binding_basis": binding_basis,
                "order_created_at": order_created_at,
                "finance_regime": finance_regime,
                "fee_type_id": fee_type_id,
                "fee_label_source": fee_label_source,
            }
        )

    @staticmethod
    def _classify_report_op(op_type: str, service_group: str) -> tuple[str, bool]:
        """Map Ozon XLSX/accrual operation type to bucket; returns (bucket, is_known)."""
        t = op_type.lower()
        g = service_group.lower()
        if t in ("сумма реализации", "возврат суммы реализации"):
            return "revenue", True
        if "пересчёт" in t or "пересчет" in t:
            return "recalculation", True
        if "продвижение бренда" in t:
            return "promotion", True
        if (
            "оплата за клик" in t
            or "продвижение с оплатой за заказ" in t
            or "реклам" in t
            or "продвижен" in g
        ):
            return "marketing", True
        if "вознагражден" in t or "комисси" in t or "комисси" in g:
            return "commission", True
        if "эквайринг" in t:
            return "acquiring", True
        if "обратн" in t or ("возврат" in t and ("логистик" in t or "достав" in t)):
            return "reverse_logistics", True
        if "логистик" in t or "магистрал" in t:
            return "logistics", True
        if "доставк" in t or "последняя миля" in t:
            return "delivery", True
        if "хранен" in t or "размещен" in t:
            return "storage", True
        if "кросс-докинг" in t or "кроссдокинг" in t:
            return "cross_docking", True
        if "fbo" in t or "обработка" in t or "приемка" in t or "приёмка" in t or "отгрузк" in t:
            return "fbo", True
        if "партнёр" in t or "партнер" in t or "выдача" in t:
            return "partners", True
        if "компенсац" in t or "декомпенсац" in t or "баллы" in t or "программ" in t:
            return "compensation", True
        if (
            "штраф" in t
            or "услуг" in t
            or "утилизац" in t
            or "удержан" in t
            or "услуг" in g
            or "продаж" in g
        ):
            return "other_services", True
        return "other_accruals", False

    def fee(
        self,
        sku: str | None,
        fee: dict[str, Any],
        type_name: str = "",
        *,
        label_source: str = "unspecified",
    ) -> Decimal:
        amt = number(fee.get("accrued"))
        cat, rule = ozon_category_rule(fee.get("type_id"), type_name)
        identity = (str(fee.get("type_id") or ""), type_name, cat, rule, label_source)
        totals = self.ozon_fee_classification.setdefault(identity, [ZERO, ZERO])
        totals[0] += 1
        totals[1] += amt
        if rule == "unclassified":
            warning = f"Не классифицировано начисление: {identity[0]} {type_name}"
            if warning not in self.warnings:
                self.warnings.append(warning)
        if sku:
            # Direct SKU-attributed marketing belongs in F (promotion/mp_cost),
            # never in transferred pool A (`marketing`).
            if cat == "marketing":
                self.rows[str(sku)]["promotion"] -= amt
                self.rows[str(sku)]["ad_direct_in_f"] -= amt
            else:
                self.rows[str(sku)][cat] -= amt
        else:
            self.pool[cat] -= amt
        return amt

    def _add_xlsx_row(self, payload: dict[str, Any]) -> None:
        total_amount = number(payload.get("total_amount"))
        self.raw_total += total_amount
        self.operations += 1
        self._running_net += total_amount

        op_day = str(payload.get("date") or "")[:10]
        accrual_id = str(payload.get("accrual_id") or "")
        op_type = str(payload.get("operation_type") or "").strip()
        xlsx_order_status = str(payload.get("operation_type") or payload.get("type") or "")
        svc_group = str(payload.get("service_group") or "").strip()
        offer_id = str(payload.get("offer_id") or "").strip()
        sku = str(payload.get("sku") or "").strip()
        qty_contrib = int(payload.get("qty_contribution") or 0)
        currency = str(payload.get("currency") or "RUB")

        bucket, is_known = self._classify_report_op(op_type, svc_group)
        if not is_known and op_type:
            msg = f"Неизвестный тип операции Ozon отнесён в «Прочие»: {op_type}"
            if msg not in self.warnings:
                self.warnings.append(msg)

        if not sku:
            if bucket == "revenue":
                self.pool["other_accruals"] -= total_amount
            elif bucket == "commission" or bucket == "recalculation":
                self.pool["other_services"] -= total_amount
            else:
                self.pool[bucket] -= total_amount
            if bucket == "marketing":
                self.ad_pool_original += total_amount
                if accrual_id:
                    self.campaign_charges[(op_day, accrual_id)] += total_amount
                    self.campaign_charges_by_id[accrual_id] += total_amount
            self._log_op(
                source="ozon_accrual_xlsx",
                day=op_day,
                operation_id=accrual_id,
                operation_type=op_type,
                sku="unallocated",
                offer_id=offer_id,
                qty_contribution=0,
                amount=total_amount,
                bucket="unallocated",
                currency=currency,
                order_id=accrual_id,
                event_pk=accrual_id,
                order_status=xlsx_order_status,
                binding_basis="Без привязки",
            )
            return

        row = self.rows[sku]
        if currency and currency != "RUB":
            msg = f"Обнаружена нерублёвая валюта операции Ozon: {currency}"
            if msg not in self.warnings:
                self.warnings.append(msg)
        self.currencies.add(currency)
        if offer_id and sku:
            self.offer_to_skus[offer_id].add(sku)
        if op_type in ("Сумма реализации", "Возврат суммы реализации"):
            self.ozon_finance_regimes[sku].add(
                ozon_finance_regime(payload.get("_bormostats_order_created_at"))
            )
        if op_type == "Сумма реализации":
            row["sales_qty"] += abs(qty_contrib)
            row["revenue"] += total_amount
            row["revenue_rf"] += total_amount
            row["buyer_revenue"] += total_amount
            row["buyer_rf"] += total_amount
            if accrual_id:
                orig = self.domestic_sales[(accrual_id, sku)]
                orig["quantity"] += Decimal(abs(qty_contrib))
                orig["gross"] += total_amount
                orig["receipt"] += total_amount
                orig["net_accrued"] += total_amount
            self.sale_events.append((op_day, accrual_id, sku, Decimal(abs(qty_contrib))))
        elif op_type == "Возврат суммы реализации":
            row["returns_qty"] -= abs(qty_contrib)
            row["revenue"] += total_amount
            row["revenue_rf"] += total_amount
            row["buyer_revenue"] += total_amount
            row["buyer_rf"] += total_amount
            self.return_events.append((op_day, accrual_id, sku, Decimal(abs(qty_contrib))))
        elif bucket == "commission":
            row["commission"] -= total_amount
            row["commission_rf"] -= total_amount
        elif bucket == "recalculation":
            row["other_services"] -= total_amount
            row["recalculation_in_f"] += total_amount
        elif bucket == "promotion":
            row["promotion"] -= total_amount
            row["ad_direct_in_f"] -= total_amount
        else:
            row[bucket] -= total_amount

        self._log_op(
            source="ozon_accrual_xlsx",
            day=op_day,
            operation_id=accrual_id,
            operation_type=op_type,
            sku=sku,
            offer_id=offer_id,
            qty_contribution=qty_contrib,
            amount=total_amount,
            bucket="recalculation" if bucket == "recalculation" else "F",
            currency=currency,
            order_id=accrual_id,
            event_pk=accrual_id,
            order_status=xlsx_order_status,
            binding_basis="Заказ и SKU" if accrual_id else "Только SKU",
        )

    def add(self, payload: dict[str, Any]) -> None:
        if payload.get("source") == "xlsx_accrual_report":
            self._add_xlsx_row(payload)
            return

        total_amount = number(payload.get("total_amount"))
        raw_total_obj = payload.get("total_amount")
        op_currency = (
            str(raw_total_obj.get("currency") or "RUB")
            if isinstance(raw_total_obj, dict)
            else str(payload.get("currency") or "RUB")
        )
        self.currencies.add(op_currency)
        if op_currency != "RUB":
            msg = f"Обнаружена нерублёвая валюта операции Ozon: {op_currency}"
            if msg not in self.warnings:
                self.warnings.append(msg)
        self.raw_total += total_amount
        self.operations += 1
        posting = payload.get("posting") or {}
        ozon_order_status = str(posting.get("status") or payload.get("type") or "")
        collect = self.collect_operations
        op_type_raw = (
            payload.get("operation_type_name")
            or payload.get("operation_type")
            or payload.get("accrued_category")
            or ""
        )
        op_type_lower = str(op_type_raw).lower() if op_type_raw else ""
        is_recalc_op = "пересч" in op_type_lower or "recalc" in op_type_lower
        delta = ZERO
        op_day_str = str(payload.get("date") or "")[:10]
        unit_num = str(payload.get("unit_number") or "")
        posting_num = str(posting.get("posting_number") or unit_num or "")
        acc_id_str = str(payload.get("accrual_id") or unit_num or "")
        sku_basis = "Заказ и SKU" if posting_num else "Только SKU"
        order_created_at = str(
            payload.get("_bormostats_order_created_at") or posting.get("created_at") or ""
        )
        finance_regime = ozon_finance_regime(order_created_at)

        raw_products = posting.get("products") or ()
        for p in raw_products:
            sku_raw = p.get("sku")
            if not sku_raw:
                continue
            sku = str(sku_raw).strip()
            if not sku:
                continue
            offer_str = str(p.get("offer_id") or "").strip()
            if offer_str:
                self.offer_to_skus[offer_str].add(sku)
            row = self.rows[sku]
            commission = p.get("commission") or {}
            revenue = number(commission.get("sale_amount"))
            comm_val = number(commission.get("commission"))
            if revenue:
                self.ozon_finance_regimes[sku].add(finance_regime)
                qty = number(p.get("quantity") or 1)
                signed_qty = -qty if revenue < 0 else qty
                row["sales_qty" if revenue > 0 else "returns_qty"] += signed_qty
                row["revenue"] += revenue
                sale_price_val = abs(number(commission.get("sale_price"))) * signed_qty
                row["buyer_revenue"] += sale_price_val
                row["revenue_rf"] += revenue
                row["buyer_rf"] += sale_price_val
                row["commission_rf"] -= comm_val
                self.sale_days[sku][str(payload["date"])[:7]] += sale_price_val
                row["commission"] -= comm_val
                delta += revenue + comm_val
                if revenue > 0 and unit_num:
                    original = self.domestic_sales[(unit_num, sku)]
                    original["quantity"] += qty
                    original["gross"] += revenue
                    original["receipt"] += abs(number(commission.get("sale_price"))) * qty
                    original["deduction"] -= comm_val
                    original["net_accrued"] += revenue + comm_val
                if revenue > 0:
                    self.sale_events.append((op_day_str, unit_num, sku, qty))
                else:
                    self.return_events.append((op_day_str, unit_num, sku, qty))
                if collect:
                    self._log_op(
                        source="ozon_accrual_api",
                        day=op_day_str,
                        operation_id=acc_id_str,
                        operation_type=(
                            "Сумма реализации" if revenue > 0 else "Возврат суммы реализации"
                        ),
                        sku=sku,
                        offer_id=offer_str,
                        qty_contribution=int(signed_qty),
                        amount=revenue,
                        bucket="F",
                        currency=op_currency,
                        order_id=posting_num,
                        event_pk=acc_id_str,
                        order_status=ozon_order_status,
                        binding_basis=sku_basis,
                        order_created_at=order_created_at,
                        finance_regime=finance_regime,
                    )
                    if comm_val:
                        self._log_op(
                            source="ozon_accrual_api",
                            day=op_day_str,
                            operation_id=acc_id_str,
                            operation_type="Вознаграждение Ozon (комиссия)",
                            sku=sku,
                            offer_id=offer_str,
                            qty_contribution=0,
                            amount=comm_val,
                            bucket="F",
                            currency=op_currency,
                            order_id=posting_num,
                            event_pk=acc_id_str,
                            order_status=ozon_order_status,
                            binding_basis=sku_basis,
                            order_created_at=order_created_at,
                            finance_regime=finance_regime,
                        )
            elif comm_val:
                row["commission"] -= comm_val
                row["commission_rf"] -= comm_val
                delta += comm_val
                if collect:
                    self._log_op(
                        source="ozon_accrual_api",
                        day=op_day_str,
                        operation_id=acc_id_str,
                        operation_type="Комиссия / корректировка комиссии",
                        sku=sku,
                        offer_id=offer_str,
                        qty_contribution=0,
                        amount=comm_val,
                        bucket="F",
                        currency=op_currency,
                        order_id=posting_num,
                        event_pk=acc_id_str,
                        order_status=ozon_order_status,
                        binding_basis=sku_basis,
                    )

            # Product-level recalculation fields (works for both single-SKU and multi-SKU postings)
            for recalc_field in (
                "recalculation",
                "service_recalculation",
                "service_cost_recalculation",
                "recalculation_amount",
            ):
                for container in (p, commission):
                    if container.get(recalc_field) is not None:
                        rec_amt = number(container.get(recalc_field))
                        if rec_amt:
                            row["other_services"] -= rec_amt
                            row["recalculation_in_f"] += rec_amt
                            delta += rec_amt
                            if collect:
                                self._log_op(
                                    source="ozon_accrual_api",
                                    day=op_day_str,
                                    operation_id=acc_id_str,
                                    operation_type="Пересчёт стоимости услуг",
                                    sku=sku,
                                    offer_id=offer_str,
                                    qty_contribution=0,
                                    amount=rec_amt,
                                    bucket="recalculation",
                                    currency=op_currency,
                                    order_id=posting_num,
                                    event_pk=acc_id_str,
                                    order_status=ozon_order_status,
                                    binding_basis=sku_basis,
                                )

            # Direct product services list (p["services"])
            for fee in p.get("services") or ():
                fee_name, label_source = ozon_fee_label(fee, payload)
                amt = self.fee(sku, fee, fee_name, label_source=label_source)
                delta += amt
                is_fee_recalc = is_recalc_op or "пересч" in fee_name.lower()
                if is_fee_recalc:
                    row["recalculation_in_f"] += amt
                if collect:
                    self._log_op(
                        source="ozon_accrual_api",
                        day=op_day_str,
                        operation_id=acc_id_str,
                        operation_type=fee_name or str(op_type_raw) or "product_service",
                        fee_type_id=str(fee.get("type_id") or ""),
                        fee_label_source=label_source,
                        sku=sku,
                        offer_id=offer_str,
                        qty_contribution=0,
                        amount=amt,
                        bucket="recalculation" if is_fee_recalc else "F",
                        currency=op_currency,
                        order_id=posting_num,
                        event_pk=acc_id_str,
                        order_status=ozon_order_status,
                        binding_basis=sku_basis,
                    )

            delivery = p.get("delivery") or {}
            services = delivery.get("services") or ()
            for fee in services:
                fee_name, label_source = ozon_fee_label(fee, payload)
                amt = self.fee(sku, fee, fee_name, label_source=label_source)
                delta += amt
                is_fee_recalc = is_recalc_op or "пересч" in fee_name.lower()
                if is_fee_recalc:
                    row["recalculation_in_f"] += amt
                if unit_num and revenue > 0:
                    self.domestic_sales[(unit_num, sku)]["net_accrued"] += amt
                if collect:
                    self._log_op(
                        source="ozon_accrual_api",
                        day=op_day_str,
                        operation_id=acc_id_str,
                        operation_type=fee_name or str(op_type_raw) or "Услуги доставки",
                        fee_type_id=str(fee.get("type_id") or ""),
                        fee_label_source=label_source,
                        sku=sku,
                        offer_id=offer_str,
                        qty_contribution=0,
                        amount=amt,
                        bucket="recalculation" if is_fee_recalc else "F",
                        currency=op_currency,
                        order_id=posting_num,
                        event_pk=acc_id_str,
                        order_status=ozon_order_status,
                        binding_basis=sku_basis,
                    )
            svc_sum = sum((number(f.get("accrued")) for f in services), ZERO)
            tot_acc = delivery.get("total_accrued")
            # Missing subtotal is not zero; explicit services remain recognized.
            diff = number(tot_acc) - svc_sum if tot_acc is not None else ZERO
            row["other_services"] -= diff
            if is_recalc_op and diff:
                row["recalculation_in_f"] += diff
            if diff and collect:
                self._log_op(
                    source="ozon_accrual_api",
                    day=op_day_str,
                    operation_id=acc_id_str,
                    operation_type="Доп. услуги доставки",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=0,
                    amount=diff,
                    bucket="recalculation" if is_recalc_op else "F",
                    currency=op_currency,
                    order_id=posting_num,
                    event_pk=acc_id_str,
                    order_status=ozon_order_status,
                    binding_basis=sku_basis,
                )
            delta += diff

        for item in (payload.get("item_fees") or {}).get("fees") or ():
            item_sku = str(item.get("sku") or "").strip() or None
            for fee in item.get("fees") or ():
                fee_name, label_source = ozon_fee_label(fee, payload)
                amt = self.fee(item_sku, fee, fee_name, label_source=label_source)
                delta += amt
                is_fee_recalc = is_recalc_op or "пересч" in fee_name.lower()
                if item_sku:
                    if is_fee_recalc:
                        self.rows[item_sku]["recalculation_in_f"] += amt
                    if collect:
                        self._log_op(
                            source="ozon_accrual_api",
                            day=op_day_str,
                            operation_id=acc_id_str,
                            operation_type=fee_name or str(op_type_raw) or "item_fee",
                            fee_type_id=str(fee.get("type_id") or ""),
                            fee_label_source=label_source,
                            sku=item_sku,
                            offer_id="",
                            qty_contribution=0,
                            amount=amt,
                            bucket="recalculation" if is_fee_recalc else "F",
                            currency=op_currency,
                            order_id=posting_num,
                            event_pk=acc_id_str,
                            order_status=ozon_order_status,
                            binding_basis=sku_basis,
                        )
                elif collect:
                    self._log_op(
                        source="ozon_accrual_api",
                        day=op_day_str,
                        operation_id=acc_id_str,
                        operation_type=fee_name or str(op_type_raw) or "item_fee_unalloc",
                        fee_type_id=str(fee.get("type_id") or ""),
                        fee_label_source=label_source,
                        sku="unallocated",
                        offer_id="",
                        qty_contribution=0,
                        amount=amt,
                        bucket="unallocated",
                        currency=op_currency,
                        order_id=posting_num,
                        event_pk=acc_id_str,
                        order_status=ozon_order_status,
                        binding_basis="Без привязки",
                    )

        non_item = payload.get("non_item_fee")
        if non_item:
            fee_name, label_source = ozon_fee_label(non_item, payload)
            amt = self.fee(None, non_item, fee_name, label_source=label_source)
            delta += amt
            fee_cat = category(non_item.get("type_id"), fee_name)
            if fee_cat == "marketing":
                # Actual Ozon dictionary ID 54 Promotion is the separate CPO debit.
                if str(non_item.get("type_id")) == "54":
                    self.cpo_charges[op_day_str].append((acc_id_str, unit_num, amt))
                    if unit_num:
                        self.cpo_finance_units.add(unit_num)
                else:
                    self.campaign_charges[(op_day_str, unit_num)] += amt
                    if unit_num:
                        self.campaign_charges_by_id[unit_num] += amt
                self.ad_pool_original += amt
            if collect:
                self._log_op(
                    source="ozon_accrual_api",
                    day=op_day_str,
                    operation_id=acc_id_str,
                    operation_type=fee_name,
                    fee_type_id=str(non_item.get("type_id") or ""),
                    fee_label_source=label_source,
                    sku="unallocated",
                    offer_id="",
                    qty_contribution=0,
                    amount=amt,
                    bucket="unallocated",
                    currency=op_currency,
                    order_id=posting_num,
                    event_pk=acc_id_str,
                    order_status=ozon_order_status,
                    binding_basis="Без привязки",
                )

        for fee in (payload.get("container_fees") or {}).get("fees") or ():
            fee_name, label_source = ozon_fee_label(fee, payload)
            amt = self.fee(None, fee, fee_name, label_source=label_source)
            delta += amt
            if collect:
                self._log_op(
                    source="ozon_accrual_api",
                    day=op_day_str,
                    operation_id=acc_id_str,
                    operation_type=fee_name,
                    fee_type_id=str(fee.get("type_id") or ""),
                    fee_label_source=label_source,
                    sku="unallocated",
                    offer_id="",
                    qty_contribution=0,
                    amount=amt,
                    bucket="unallocated",
                    currency=op_currency,
                    order_id=posting_num,
                    event_pk=acc_id_str,
                    order_status=ozon_order_status,
                    binding_basis="Без привязки",
                )

        remainder = total_amount - delta
        if remainder != ZERO:
            valid_products = [p for p in raw_products if str(p.get("sku") or "").strip()]
            # If the payload is a single-SKU posting operation without unallocated
            # non-item/container fees, attribute the item-level remainder to that SKU.
            if (
                len(valid_products) == 1
                and not non_item
                and not ((payload.get("container_fees") or {}).get("fees") or ())
            ):
                single_sku = str(valid_products[0].get("sku") or "").strip()
                self.rows[single_sku]["other_services"] -= remainder
                if is_recalc_op:
                    self.rows[single_sku]["recalculation_in_f"] += remainder
                if collect:
                    self._log_op(
                        source="ozon_accrual_api",
                        day=op_day_str,
                        operation_id=acc_id_str,
                        operation_type=str(op_type_raw) or "Пересчёт стоимости услуг",
                        sku=single_sku,
                        offer_id=str(valid_products[0].get("offer_id") or ""),
                        qty_contribution=0,
                        amount=remainder,
                        bucket="recalculation" if is_recalc_op else "F",
                        currency=op_currency,
                        order_id=posting_num,
                        event_pk=acc_id_str,
                        order_status=ozon_order_status,
                        binding_basis=sku_basis,
                    )
            else:
                self.pool["other_accruals"] -= remainder
                if collect:
                    self._log_op(
                        source="ozon_accrual_api",
                        day=op_day_str,
                        operation_id=acc_id_str,
                        operation_type=str(op_type_raw) or "Прочее начисление",
                        sku="unallocated",
                        offer_id="",
                        qty_contribution=0,
                        amount=remainder,
                        bucket="unallocated",
                        currency=op_currency,
                        order_id=posting_num,
                        event_pk=acc_id_str,
                        order_status=ozon_order_status,
                        binding_basis="Без привязки",
                    )
        self._running_net += total_amount

    def net(self) -> Decimal:
        return sum(
            (
                r["revenue"]
                + r.get("eaeu_net", ZERO)
                - r["commission"]
                - sum((r[e] for e in EXPENSES), ZERO)
                for r in self.rows.values()
            ),
            ZERO,
        ) - sum(self.pool.values(), ZERO)

    def add_buyouts(
        self,
        day: Any,
        payload: dict[str, Any],
        *,
        mode: str = "confirmed",
    ) -> None:
        if mode == "exclude":
            return
        from .ozon_buyouts import parse_buyouts

        for record in parse_buyouts(payload):
            identity = (record["posting_number"], record["sku"])
            sku = record["sku"]
            row = self.rows[sku]

            if identity in self.seen_buyouts:
                prev = self.seen_buyouts[identity]
                self.buyout_overlap_count += 1
                if prev == record:
                    continue
                if prev["quantity"] != record["quantity"]:
                    # No stable event identifier distinguishes a replacement from
                    # a second partial buyout. Do not silently add quantity.
                    self.buyout_conflicts.add(identity)
                    continue
                original = self.domestic_sales.get(identity)
                if original:
                    base = original.get("net_accrued", original.get("receipt", ZERO))
                    prev_extra = max(ZERO, prev["receipt"] - base)
                    new_extra = max(ZERO, record["receipt"] - base)
                    extra_receipt = new_extra - prev_extra
                else:
                    extra_receipt = record["receipt"] - prev["receipt"]
                if self.calc_version == "legacy" and not original:
                    gross_delta = record["gross"] - prev["gross"]
                    deduction_delta = record["deduction"] - prev["deduction"]
                    row["revenue"] += gross_delta
                    row["revenue_cis"] += gross_delta
                    row["buyer_revenue"] += extra_receipt
                    row["buyer_cis"] += extra_receipt
                    row["commission"] += deduction_delta
                    row["commission_cis"] += deduction_delta
                else:
                    row["eaeu_net"] += extra_receipt
                    row["revenue_cis"] += extra_receipt
                    row["buyer_cis"] += extra_receipt
                self.buyout_receipts += extra_receipt
                self.raw_total += extra_receipt
                self.seen_buyouts[identity] = record
                if extra_receipt:
                    self._log_op(
                        source="ozon_eaeu_buyout",
                        day=str(day)[:10],
                        operation_id=record["posting_number"],
                        operation_type="Корректировка ЕАЭС (нетто)",
                        sku=sku,
                        offer_id=record.get("offer_id") or "",
                        qty_contribution=0,
                        amount=extra_receipt,
                        bucket="E",
                        order_id=record["posting_number"],
                        event_pk=f"{record['posting_number']}:{sku}:{str(day)[:10]}:correction",
                        binding_basis="Заказ и SKU",
                    )
                continue

            self.seen_buyouts[identity] = record
            original = self.domestic_sales.get(identity)
            if original:
                # Quantity is already counted in domestic sales (F); compare vs domestic net.
                self.buyout_overlap_count += 1
                domestic_net = original.get("net_accrued", original.get("receipt", ZERO))
                missing_money = record["receipt"] - domestic_net
                if missing_money != ZERO and missing_money > ZERO:
                    row["eaeu_net"] += missing_money
                    row["revenue_cis"] += missing_money
                    row["buyer_cis"] += missing_money
                    self.buyout_receipts += missing_money
                    self.raw_total += missing_money
                    self._log_op(
                        source="ozon_eaeu_buyout",
                        day=str(day)[:10],
                        operation_id=record["posting_number"],
                        operation_type="Доплата ЕАЭС (нетто)",
                        sku=sku,
                        offer_id=record.get("offer_id") or "",
                        qty_contribution=0,
                        amount=missing_money,
                        bucket="E",
                        order_id=record["posting_number"],
                        event_pk=record["posting_number"],
                        binding_basis="Заказ и SKU",
                    )
                continue

            row["sales_cis"] += record["quantity"]
            self.buyout_events.append(
                (str(day)[:10], record["posting_number"], sku, record["quantity"])
            )
            if self.calc_version == "legacy":
                row["revenue"] += record["gross"]
                row["revenue_cis"] += record["gross"]
                row["buyer_revenue"] += record["receipt"]
                row["buyer_cis"] += record["receipt"]
                row["commission"] += record["deduction"]
                row["commission_cis"] += record["deduction"]
            else:
                row["eaeu_net"] += record["receipt"]
                row["revenue_cis"] += record["receipt"]
                row["buyer_cis"] += record["receipt"]
            self.sale_days[sku][str(day)[:7]] += record["receipt"]
            self.cis_sale_days[sku][str(day)[:7]] += record["receipt"]
            self.buyout_receipts += record["receipt"]
            self.raw_total += record["receipt"]
            self._log_op(
                source="ozon_eaeu_buyout",
                day=str(day)[:10],
                operation_id=record["posting_number"],
                operation_type=(
                    "Возврат/корректировка ЕАЭС (нетто)"
                    if record["receipt"] < ZERO
                    else "Выкуп ЕАЭС (нетто)"
                ),
                sku=sku,
                offer_id=record.get("offer_id") or "",
                qty_contribution=int(record["quantity"]),
                amount=record["receipt"],
                bucket="E",
                order_id=record["posting_number"],
                event_pk=record["posting_number"],
                binding_basis="Заказ и SKU",
            )

    def allocate(self) -> dict[str, Decimal]:
        original_pool = dict(self.pool)
        for key, amount in original_pool.items():
            if amount:
                self.rows["unallocated"][key] += amount
                if key == "marketing":
                    self.rows["unallocated"]["ad_transferred"] -= amount
        self.pool.clear()
        if abs(self.net() - self.raw_total) > CENT:
            raise ValueError("Article attribution does not reconcile to the raw accruals")
        return original_pool

    def _log_ad_transfer(self, day: str, campaign: str, sku: str, amount: Decimal) -> None:
        """Transfer an expense between rows, never create another store expense."""
        effect = "расход" if amount < ZERO else "возврат"
        key = f"ad:{campaign}:{day}:{sku}:{effect}"
        for target, delta, label in (
            (sku, amount, "Реклама по SKU (перенос)"),
            ("unallocated", -amount, "Обратная сторона переноса рекламы"),
        ):
            self._log_op(
                source="ozon_performance_api",
                day=day,
                operation_id=campaign,
                operation_type=label,
                sku=target,
                offer_id="",
                qty_contribution=0,
                amount=delta,
                bucket="A",
                event_pk=f"{key}:{target}",
                binding_basis="Без привязки" if target == "unallocated" else "Только SKU",
                storno_ref=key,
            )

    def bind_ad_costs(
        self,
        records: Iterable[Any],
        *,
        ad_mode: str = "strict",
    ) -> tuple[Decimal, int]:
        """Reclassify confirmed campaign charges, independently of report row order.

        Performance rows describe attribution, not an additional financial charge.
        An over-budget group with several SKUs cannot establish which SKU incurred
        the remaining confirmed expense. Keep such a remainder at account level.
        """
        pool_before = self.rows.get("unallocated", {}).get("marketing", ZERO)
        self.ad_pool_original = -pool_before
        if ad_mode == "disabled":
            self.ad_allocation_status = "disabled"
            self.ad_allocated_to_skus = ZERO
            self.ad_discrepancy = ZERO
            return ZERO, 0

        by_campaign: dict[str, dict[tuple[str, str], Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        refunds: dict[str, dict[tuple[str, str], Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        for day, campaign, sku, cost in records:
            amount = number(cost)
            if amount == ZERO:
                continue
            cid, sku_str = str(campaign), str(sku)
            if not cid or cid in self.cpo_finance_units or not sku_str or sku_str == "unallocated":
                continue
            key = (str(day)[:10], sku_str)
            (by_campaign if amount > ZERO else refunds)[cid][key] += abs(amount)

        linked = ZERO
        matched: set[tuple[str, str]] = set()
        ambiguous: set[str] = set()
        discrepancies: dict[str, Decimal] = {}
        rounding_adjustments: list[dict[str, Any]] = []
        report_campaigns = set(by_campaign) | set(refunds)
        finance_campaigns = {
            cid for cid, value in self.campaign_charges_by_id.items() if value != ZERO
        }
        finance_by_day: dict[str, dict[str, Decimal]] = defaultdict(dict)
        for (day, cid), value in self.campaign_charges.items():
            finance_by_day[cid][str(day)[:10]] = max(ZERO, -value)

        def move(day: str, cid: str, sku: str, expense: Decimal) -> None:
            nonlocal linked
            if expense == ZERO:
                return
            self.rows[sku]["marketing"] += expense
            self.rows[sku]["ad_transferred"] -= expense
            self.rows["unallocated"]["marketing"] -= expense
            self.rows["unallocated"]["ad_transferred"] += expense
            linked += expense
            matched.add((day, cid))
            self._log_ad_transfer(day, cid, sku, -expense)

        for cid in sorted(report_campaigns):
            requests = dict(by_campaign.get(cid, {}))
            refund_requests = refunds.get(cid, {})
            confirmed = -self.campaign_charges_by_id.get(cid, ZERO)
            # CPC reports round at the SKU/day level and finance at campaign/day.
            # Only reconcile a one-kopeck residual if EVERY charged day of this
            # campaign is covered, all daily differences are <=1 kopeck and no
            # refunds or financing across dates are involved. Preserve an audit.
            groups_for_rounding: dict[str, list[tuple[str, str]]] = defaultdict(list)
            for key in requests:
                groups_for_rounding[key[0]].append(key)
            financial_days = {d: v for d, v in finance_by_day[cid].items() if v != ZERO}
            if (
                not refund_requests
                and confirmed > ZERO
                and set(groups_for_rounding) == set(financial_days)
                and sum(financial_days.values(), ZERO) == confirmed
            ):
                adjustments = {
                    d: financial_days[d] - sum((requests[k] for k in ks), ZERO)
                    for d, ks in groups_for_rounding.items()
                }
                if all(abs(v) <= CENT for v in adjustments.values()):
                    for d, delta in sorted(adjustments.items()):
                        if not delta:
                            continue
                        key = max(groups_for_rounding[d], key=lambda k: (requests[k], k[1]))
                        original = requests[key]
                        if original + delta < ZERO:
                            continue
                        requests[key] += delta
                        rounding_adjustments.append(
                            {
                                "campaign_id": cid,
                                "day": d,
                                "sku": key[1],
                                "report_rub": float(original),
                                "adjustment_rub": float(delta),
                                "allocated_rub": float(requests[key]),
                            }
                        )
            reported = sum(requests.values(), ZERO) - sum(refund_requests.values(), ZERO)
            discrepancies[cid] = reported - confirmed
            cap = max(ZERO, confirmed)
            assigned: dict[str, Decimal] = defaultdict(lambda: ZERO)
            pending = dict(requests)
            # The finance cap is NET of refunds. Cancel report refunds only
            # against the same campaign/SKU before allocating that net cap.
            # This avoids counting a supported refund twice (100 - 25 = 75).
            if ZERO <= reported <= cap:
                request_keys: dict[str, list[tuple[str, str]]] = defaultdict(list)
                for key in sorted(pending):
                    request_keys[key[1]].append(key)
                remaining_refunds: dict[tuple[str, str], Decimal] = {}
                for key, amount in sorted(refund_requests.items()):
                    for req in request_keys.get(key[1], []):
                        take = min(amount, pending[req])
                        pending[req] -= take
                        amount -= take
                        if amount == ZERO:
                            break
                    if amount > ZERO:
                        remaining_refunds[key] = amount
                refund_requests = remaining_refunds

            def assign(
                key: tuple[str, str],
                amount: Decimal,
                campaign: str = cid,
                sku_assigned: dict[str, Decimal] = assigned,
                outstanding: dict[tuple[str, str], Decimal] = pending,
            ) -> None:
                nonlocal cap
                if amount <= ZERO:
                    return
                day, sku = key
                move(day, campaign, sku, amount)
                sku_assigned[sku] += amount
                outstanding[key] -= amount
                cap -= amount

            # If all reported costs fit the campaign's actual charge, dates may
            # differ because the finance charge is posted after ad consumption.
            if sum(pending.values(), ZERO) > cap:
                # Prefer fully confirmed same-day groups, not the first row in
                # a partially funded group. Reserve remaining campaign cap for
                # the pending groups; never use another campaign's balance.
                groups: dict[str, list[tuple[str, str]]] = defaultdict(list)
                for key in pending:
                    groups[key[0]].append(key)
                for day, keys in sorted(groups.items()):
                    amount = sum((pending[key] for key in keys), ZERO)
                    if amount <= min(cap, finance_by_day[cid].get(day, ZERO)):
                        for key in sorted(keys):
                            assign(key, pending[key])

            remaining = {key: value for key, value in pending.items() if value > ZERO}
            if remaining and cap > ZERO:
                total = sum(remaining.values(), ZERO)
                if total <= cap or len({key[1] for key in remaining}) == 1:
                    for key in sorted(remaining):
                        assign(key, min(pending[key], cap))
                else:
                    # No evidence for which of the remaining SKUs is funded.
                    ambiguous.add(cid)

            # A report refund may reverse spend attributed to that same
            # campaign and SKU, or use a confirmed positive finance adjustment.
            # Never offset the spend of another campaign for the same SKU.
            refund_cap = max(ZERO, -confirmed)
            refund_left: dict[tuple[str, str], Decimal] = {}
            for key, amount in sorted(refund_requests.items()):
                day, sku = key
                reversal = min(amount, assigned[sku])
                if reversal:
                    move(day, cid, sku, -reversal)
                    assigned[sku] -= reversal
                if amount > reversal:
                    refund_left[key] = amount - reversal
            if refund_left and refund_cap > ZERO:
                total_refunds = sum(refund_left.values(), ZERO)
                if total_refunds <= refund_cap or len({key[1] for key in refund_left}) == 1:
                    for (day, sku), amount in sorted(refund_left.items()):
                        take = min(amount, refund_cap)
                        move(day, cid, sku, -take)
                        refund_cap -= take
                else:
                    ambiguous.add(cid)

        # Report/finance mismatch is separate from the still-unattributed pool.
        # Absolute per-campaign differences prevent unrelated over/under-spend
        # from cancelling out in the displayed diagnostic.
        self.ad_discrepancy = sum((abs(v) for v in discrepancies.values()), ZERO)
        self.ad_allocated_to_skus = -linked
        unallocated = self.rows.get("unallocated", {}).get("marketing", ZERO)
        self.ad_reconciliation = {
            "finance_campaigns": len(finance_campaigns),
            "report_campaigns": len(report_campaigns),
            "matched_campaigns": len({cid for _, cid in matched}),
            "finance_without_report": sorted(finance_campaigns - report_campaigns),
            "report_without_finance": sorted(report_campaigns - finance_campaigns),
            "ambiguous_campaigns": sorted(ambiguous),
            "report_days": sorted(
                {day for vals in (*by_campaign.values(), *refunds.values()) for day, _ in vals}
            ),
            "unallocated_rub": float(unallocated),
            "discrepancy_rub": float(self.ad_discrepancy),
            "rounding_adjustments": rounding_adjustments,
            "rounding_net_rub": float(
                sum((number(x["adjustment_rub"]) for x in rounding_adjustments), ZERO)
            ),
        }
        if ambiguous or (report_campaigns & finance_campaigns and self.ad_discrepancy > CENT):
            self.ad_allocation_status = "partial"
        elif abs(unallocated) <= CENT and self.ad_discrepancy <= CENT:
            self.ad_allocation_status = "full"
        elif linked != ZERO:
            self.ad_allocation_status = "partial"
        else:
            self.ad_allocation_status = "unallocated"

        if abs(self.net() - self.raw_total) > CENT:
            raise ValueError("Performance binding changed the source finance total")
        return linked, len(matched)

    def bind_cpo_costs(
        self, daily: Mapping[str, list[dict[str, Any]]], *, ad_mode: str = "strict"
    ) -> Decimal:
        """Allocate only exact day-level type-54 debits, never add a second expense.

        CPO is a distinct source from CPC. Sold SKU is the cost-bearing product;
        promoted SKU remains separately auditable. Any unmatched day stays common.
        """
        if ad_mode == "disabled":
            return ZERO
        linked = ZERO
        discrepancies = ZERO
        matched_days: list[str] = []
        missing_days: list[str] = []
        mismatch_days: list[dict[str, Any]] = []
        zero_days: list[str] = []
        daily_control: list[dict[str, Any]] = []
        for day in sorted(set(self.cpo_charges) | set(daily)):
            charges = self.cpo_charges.get(day, [])
            confirmed = -sum((x[2] for x in charges), ZERO)
            if day not in daily:
                if charges:
                    missing_days.append(day)
                    daily_control.append(
                        {
                            "day": day,
                            "finance_rub": float(confirmed),
                            "report_rub": None,
                            "status": "missing",
                        }
                    )
                continue
            rows = daily[day]
            reported = sum((number(r["cost"]) for r in rows), ZERO)
            if not charges and not any(number(r["cost"]) for r in rows):
                zero_days.append(day)
                daily_control.append(
                    {"day": day, "finance_rub": 0, "report_rub": 0, "status": "zero"}
                )
                continue
            if not charges or reported != confirmed:
                discrepancies += abs(reported - confirmed)
                daily_control.append(
                    {
                        "day": day,
                        "finance_rub": float(confirmed),
                        "report_rub": float(reported),
                        "status": "mismatch",
                    }
                )
                mismatch_days.append(
                    {
                        "day": day,
                        "finance_rub": float(confirmed),
                        "report_rub": float(reported),
                        "delta_rub": float(reported - confirmed),
                    }
                )
                continue
            matched_days.append(day)
            daily_control.append(
                {
                    "day": day,
                    "finance_rub": float(confirmed),
                    "report_rub": float(reported),
                    "status": "matched",
                }
            )
            # Exact account-day finance group. If multiple accruals exist, identify
            # the group using the source day, not a fictional posting/campaign ID.
            op_id = charges[0][0] if len(charges) == 1 else f"cpo-day:{day}"
            for r in rows:
                sku = str(r["sku"])
                amount = number(r["cost"])
                if not amount:
                    continue
                if r.get("raw", {}).get("vendor_code"):
                    self.offer_to_skus[str(r["raw"]["vendor_code"])].add(sku)
                self.rows[sku]["marketing"] += amount
                self.rows[sku]["ad_transferred"] -= amount
                self.rows["unallocated"]["marketing"] -= amount
                self.rows["unallocated"]["ad_transferred"] += amount
                linked += amount
                event = f"cpo:{day}:{r['order_id']}:{sku}:{r['adv_sku']}"
                for target, delta, label in (
                    (sku, -amount, "Оплата за заказ (CPO) — перенос"),
                    ("unallocated", amount, "Оплата за заказ (CPO) — встречная запись"),
                ):
                    self._log_op(
                        source="ozon_cpo_api",
                        day=day,
                        operation_id=op_id,
                        operation_type=f"{label}; продвигаемый SKU {r['adv_sku']}",
                        sku=target,
                        offer_id=str(r.get("raw", {}).get("vendor_code") or "")
                        if target == sku
                        else "",
                        qty_contribution=0,
                        amount=delta,
                        bucket="A",
                        order_id=str(r["order_number"]),
                        item_id=str(r["order_id"]),
                        event_pk=f"{event}:{target}",
                        storno_ref=event,
                        fee_type_id="54",
                        fee_label_source="official_cpo_report",
                        binding_basis="Заказ и SKU" if target == sku else "Без привязки",
                    )
        self.ad_allocated_to_skus -= linked
        self.ad_discrepancy += discrepancies
        unallocated = self.rows.get("unallocated", {}).get("marketing", ZERO)
        self.cpo_reconciliation = {
            "linked_rub": float(linked),
            "finance_rub": float(
                -sum((x[2] for vals in self.cpo_charges.values() for x in vals), ZERO)
            ),
            "matched_days": matched_days,
            "zero_days": zero_days,
            "missing_days": missing_days,
            "mismatch_days": mismatch_days,
            "daily": daily_control,
            "status": "partial"
            if missing_days or mismatch_days
            else "matched"
            if matched_days or zero_days
            else "unavailable",
        }
        self.ad_reconciliation["cpo"] = self.cpo_reconciliation
        self.ad_reconciliation["unallocated_rub"] = float(unallocated)
        self.ad_reconciliation["discrepancy_rub"] = float(self.ad_discrepancy)
        if missing_days or mismatch_days or self.ad_discrepancy > CENT:
            self.ad_allocation_status = (
                "partial" if self.ad_allocated_to_skus != ZERO else "unallocated"
            )
        elif abs(unallocated) <= CENT:
            self.ad_allocation_status = "full"
        elif self.ad_allocated_to_skus != ZERO:
            self.ad_allocation_status = "partial"
        if abs(self.net() - self.raw_total) > CENT:
            raise ValueError("CPO allocation changed the source finance total")
        return linked

    def add_wb_realization_row(self, payload: dict[str, Any], *, default_day: str = "") -> None:
        """Process one line from raw_wb_sales_report (camelCase or snake_case) in O(1)."""
        self.operations += 1
        collect = self.collect_operations

        def _pick(*keys: str, default: Any = 0) -> Any:
            for key in keys:
                val = payload.get(key)
                if val is not None:
                    return val
            return default

        nm_id = str(_pick("nm_id", "nmId", default="")).strip()
        sku = nm_id if (nm_id and nm_id != "0") else "unallocated"
        offer_str = str(_pick("sa_name", "supplierArticle", "offer_id", default="")).strip()
        if offer_str and sku != "unallocated":
            self.offer_to_skus[offer_str].add(sku)
        op_currency = str(_pick("currency_name", "currency", default="RUB") or "RUB").strip()
        self.currencies.add(op_currency)
        if op_currency != "RUB":
            msg = f"Обнаружена нерублёвая валюта операции WB: {op_currency}"
            if msg not in self.warnings:
                self.warnings.append(msg)

        op_day = str(_pick("rr_dt", "sale_dt", "order_dt", default=default_day) or default_day)[:10]
        rrd_id = str(_pick("rrd_id", default="") or "")
        op_id = str(_pick("rrd_id", "srid", "gi_id", default="wb"))
        srid = str(_pick("srid", "rrd_id", default=""))
        wb_order_id = str(srid or rrd_id or "")
        wb_event_pk = str(rrd_id or op_id)
        wb_order_status = str(
            payload.get("doc_type_name")
            or payload.get("docTypeName")
            or payload.get("supplier_oper_name")
            or ""
        )
        wb_basis = "Без привязки" if sku == "unallocated" else "Заказ и SKU"

        doc_type = (
            str(_pick("doc_type_name", "docTypeName", "doc_type", default="")).strip().lower()
        )
        oper_name = (
            str(_pick("supplier_oper_name", "sellerOperName", "oper_name", default=""))
            .strip()
            .lower()
        )

        qty = number(_pick("quantity", default=0))
        seller_amount = number(
            _pick("retail_price_withdisc_rub", "retailPriceWithDisc", default=0)
        ) * abs(qty)
        buyer_amount = number(_pick("retail_amount", "retailAmount", default=0))
        for_pay = number(_pick("ppvz_for_pay", "forPay", default=0))
        delivery = abs(
            number(
                _pick(
                    "delivery_rub",
                    "rebill_logistic_cost",
                    "deliveryService",
                    "rebillLogisticCost",
                    default=0,
                )
            )
        )
        storage = abs(number(_pick("storage_fee", "paidStorage", default=0)))
        penalty = abs(number(_pick("penalty", default=0)))
        deduction = abs(number(_pick("deduction", default=0)))
        acceptance = abs(number(_pick("acceptance", "paidAcceptance", default=0)))
        additional = number(_pick("additional_payment", "additionalPayment", default=0))
        acquiring = abs(number(_pick("acquiring_fee", "acquiringFee", default=0)))

        is_storno = "сторно" in doc_type or "сторно" in oper_name
        has_return = "возврат" in doc_type or "возврат" in oper_name
        has_sale = ("продаж" in doc_type or "продаж" in oper_name) and not has_return
        is_sale = (has_sale and not is_storno) or (has_return and is_storno)
        is_return = (has_return and not is_storno) or (has_sale and is_storno)
        base_bucket = "unallocated" if sku == "unallocated" else "F"

        target = self.rows[sku]
        if is_sale:
            target["sales_qty"] += qty
            target["revenue"] += seller_amount
            target["revenue_rf"] += seller_amount
            target["buyer_revenue"] += buyer_amount
            target["buyer_rf"] += buyer_amount
            comm = max(ZERO, seller_amount - for_pay)
            target["commission"] += comm
            target["commission_rf"] += comm
            self.raw_total += for_pay
            if sku != "unallocated":
                self.sale_events.append((op_day, srid, sku, qty))
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Продажа WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=int(qty),
                    amount=seller_amount,
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )
                if comm:
                    self._log_op(
                        source="wb_sales_report",
                        day=op_day,
                        operation_id=op_id,
                        operation_type="Комиссия WB",
                        sku=sku,
                        offer_id=offer_str,
                        qty_contribution=0,
                        amount=-comm,
                        bucket=base_bucket,
                        currency=op_currency,
                        order_id=wb_order_id,
                        event_pk=wb_event_pk,
                        order_status=wb_order_status,
                        binding_basis=wb_basis,
                    )
        elif is_return:
            target["returns_qty"] -= abs(qty)
            target["revenue"] -= abs(seller_amount)
            target["revenue_rf"] -= abs(seller_amount)
            target["buyer_revenue"] -= abs(buyer_amount)
            target["buyer_rf"] -= abs(buyer_amount)
            comm = max(ZERO, abs(seller_amount) - abs(for_pay))
            target["commission"] -= comm
            target["commission_rf"] -= comm
            self.raw_total -= abs(for_pay)
            if sku != "unallocated":
                self.return_events.append((op_day, srid, sku, abs(qty)))
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Возврат WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=-int(abs(qty)),
                    amount=-abs(seller_amount),
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )
                if comm:
                    self._log_op(
                        source="wb_sales_report",
                        day=op_day,
                        operation_id=op_id,
                        operation_type="Возврат комиссии WB",
                        sku=sku,
                        offer_id=offer_str,
                        qty_contribution=0,
                        amount=comm,
                        bucket=base_bucket,
                        currency=op_currency,
                        order_id=wb_order_id,
                        event_pk=wb_event_pk,
                        order_status=wb_order_status,
                        binding_basis=wb_basis,
                    )

        if acquiring:
            target["acquiring"] += acquiring
            self.raw_total -= acquiring
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Эквайринг WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=0,
                    amount=-acquiring,
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )
        if delivery:
            if is_return or "возврат" in oper_name:
                target["reverse_logistics"] += delivery
            else:
                target["logistics"] += delivery
            self.raw_total -= delivery
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Логистика WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=0,
                    amount=-delivery,
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )
        if storage:
            target["storage"] += storage
            self.raw_total -= storage
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Хранение WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=0,
                    amount=-storage,
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )
        if acceptance:
            target["cross_docking"] += acceptance
            self.raw_total -= acceptance
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Платная приёмка WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=0,
                    amount=-acceptance,
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )
        if penalty or deduction:
            target["other_services"] += penalty + deduction
            self.raw_total -= penalty + deduction
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Штрафы и удержания WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=0,
                    amount=-(penalty + deduction),
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )
        if additional:
            target["other_services"] -= additional
            self.raw_total += additional
            if collect:
                self._log_op(
                    source="wb_sales_report",
                    day=op_day,
                    operation_id=op_id,
                    operation_type="Доплата WB",
                    sku=sku,
                    offer_id=offer_str,
                    qty_contribution=0,
                    amount=additional,
                    bucket=base_bucket,
                    currency=op_currency,
                    order_id=wb_order_id,
                    event_pk=wb_event_pk,
                    order_status=wb_order_status,
                    binding_basis=wb_basis,
                )

    def add_standardized_sale(
        self,
        *,
        sku: str,
        qty: Decimal,
        revenue: Decimal,
        buyer_revenue: Decimal | None,
        commission: Decimal,
        acquiring: Decimal,
        logistics: Decimal,
        day: str = "",
        order_id: str = "",
        offer_id: str = "",
        source: str = "standardized_sale",
        currency: str = "RUB",
    ) -> None:
        """Process a normalized sale/return row in O(1) (used for YM and WB fallback)."""
        self.operations += 1
        sku_key = sku or "unallocated"
        if offer_id and sku_key != "unallocated":
            self.offer_to_skus[offer_id].add(sku_key)
        self.currencies.add(currency)
        if currency != "RUB":
            msg = f"Обнаружена нерублёвая валюта операции: {currency}"
            if msg not in self.warnings:
                self.warnings.append(msg)
        target = self.rows[sku_key]
        if qty >= ZERO:
            target["sales_qty"] += qty
            if sku_key != "unallocated" and qty > ZERO:
                self.sale_events.append((day[:10], order_id, sku_key, qty))
        else:
            target["returns_qty"] += qty
            if sku_key != "unallocated":
                self.return_events.append((day[:10], order_id, sku_key, abs(qty)))
        target["revenue"] += revenue
        target["revenue_rf"] += revenue
        if buyer_revenue is None:
            self.missing_buyer_skus.add(sku_key)
        else:
            target["buyer_revenue"] += buyer_revenue
            target["buyer_rf"] += buyer_revenue
        target["commission"] += commission
        target["commission_rf"] += commission
        target["acquiring"] += acquiring
        target["logistics"] += logistics
        net_val = revenue - commission - acquiring - logistics
        self.raw_total += net_val
        if self.collect_operations:
            bucket = "unallocated" if sku_key == "unallocated" else "F"
            basis = (
                "Без привязки"
                if sku_key == "unallocated"
                else ("Заказ и SKU" if order_id else "Только SKU")
            )
            self._log_op(
                source=source,
                day=day[:10],
                operation_id=order_id or f"{source}:{sku_key}",
                operation_type="Возврат" if qty < ZERO else "Продажа",
                sku=sku_key,
                offer_id=offer_id,
                qty_contribution=int(qty),
                amount=net_val,
                bucket=bucket,
                currency=currency,
                order_id=order_id,
                event_pk=order_id or f"{source}:{sku_key}",
                binding_basis=basis,
            )


# (account_id, sku_or_product_id)
type ArticleKey = tuple[str, str]


@dataclass
class ArticleAccumulator:
    """Mutable O(1) per-article accumulator scoped to a single (account_id, sku)."""

    account_id: str
    marketplace: str
    sku: str
    offer_id: str = ""
    title: str = ""
    image_url: str | None = None
    cost_price_rub: float | None = None

    sales_qty: int = 0
    returns_qty: int = 0
    sales_rub: float = 0.0
    returns_rub: float = 0.0
    commission_rub: float = 0.0
    acquiring_rub: float = 0.0
    logistics_rub: float = 0.0
    reverse_logistics_rub: float = 0.0
    storage_rub: float = 0.0
    other_mp_fees_rub: float = 0.0
    direct_ad_cost_rub: float = 0.0

    @property
    def net_qty(self) -> int:
        return self.sales_qty - self.returns_qty

    @property
    def net_revenue_rub(self) -> float:
        return self.sales_rub - abs(self.returns_rub)

    @property
    def total_mp_fees_rub(self) -> float:
        """Signed sum of marketplace deductions (negative when charges exceed compensations)."""
        return (
            self.commission_rub
            + self.acquiring_rub
            + self.logistics_rub
            + self.reverse_logistics_rub
            + self.storage_rub
            + self.other_mp_fees_rub
        )

    @property
    def net_accrued_before_unallocated_rub(self) -> float:
        """O(1) net accrued directly attributed to this SKU."""
        return self.sales_rub - abs(self.returns_rub) + self.total_mp_fees_rub


@dataclass(frozen=True)
class ArticleEconomicsRow:
    """Finalized unit economics row ready for API serialization or aggregation."""

    marketplace: str
    account_id: str
    sku: str
    offer_id: str
    title: str
    image_url: str | None
    sales_qty: int
    returns_qty: int
    net_qty: int
    sales_rub: float
    returns_rub: float
    net_revenue_rub: float
    commission_rub: float
    acquiring_rub: float
    logistics_rub: float
    reverse_logistics_rub: float
    storage_rub: float
    other_mp_fees_rub: float
    allocated_mp_overhead_rub: float
    net_accrued_rub: float
    unit_cost_rub: float | None
    cogs_rub: float
    missing_cost: bool
    direct_ad_cost_rub: float
    allocated_ad_cost_rub: float
    total_ad_cost_rub: float
    gross_profit_rub: float
    allocated_indirect_expenses_rub: float
    operating_profit_rub: float
    allocated_tax_rub: float
    net_profit_rub: float
    margin_pct: float
    markup_pct: float | None
    abc_revenue_class: str = "C"
    abc_profit_class: str = "C"


@dataclass(frozen=True)
class ArticleEconomicsReport:
    """Complete report with rows, totals, and data-quality flags."""

    items: list[ArticleEconomicsRow]
    missing_cost_offers: list[str]
    tax_status: str
    tax_enabled: bool
    total_revenue_rub: float
    total_net_accrued_rub: float
    total_cogs_rub: float
    total_ad_cost_rub: float
    total_indirect_expenses_rub: float
    total_tax_rub: float
    total_net_profit_rub: float


@dataclass
class ArticleEconomicsEngine:
    """Standalone in-memory O(N + S) calculator for article-level unit economics.

    Used for fast in-memory aggregation and multi-account ABC classification
    (separate from the Decimal-exact ``AccrualEconomics`` engine used by
    ``ArticleEconomicsService`` and ``PnlService``).
    """

    _items: dict[ArticleKey, ArticleAccumulator] = field(default_factory=dict)
    _offer_to_sku: dict[tuple[str, str], str] = field(default_factory=dict)
    _unallocated_mp_by_account: defaultdict[str, float] = field(
        default_factory=lambda: defaultdict(float)
    )
    _unallocated_ad_by_account: defaultdict[str, float] = field(
        default_factory=lambda: defaultdict(float)
    )
    _running_attributed_net: float = 0.0

    def register_card(
        self,
        *,
        account_id: str,
        marketplace: str,
        sku: str,
        offer_id: str = "",
        title: str = "",
        image_url: str | None = None,
        cost_price_rub: float | None = None,
    ) -> ArticleAccumulator:
        """Register or enrich a product card under composite key (account_id, sku)."""
        norm_sku = str(sku).strip()
        norm_offer = str(offer_id).strip()
        key: ArticleKey = (account_id, norm_sku)
        acc = self._items.get(key)
        if acc is None:
            acc = ArticleAccumulator(
                account_id=account_id,
                marketplace=marketplace,
                sku=norm_sku,
                offer_id=norm_offer,
                title=title,
                image_url=image_url,
                cost_price_rub=cost_price_rub,
            )
            self._items[key] = acc
        else:
            if norm_offer and not acc.offer_id:
                acc.offer_id = norm_offer
            if title and not acc.title:
                acc.title = title
            if image_url and not acc.image_url:
                acc.image_url = image_url
            if cost_price_rub is not None and cost_price_rub > 0:
                acc.cost_price_rub = cost_price_rub

        if norm_offer:
            self._offer_to_sku[(account_id, norm_offer)] = norm_sku
        return acc

    def resolve_sku(self, account_id: str, sku_or_offer: str) -> str:
        """Resolve an offer_id to its canonical SKU within the same account."""
        candidate = str(sku_or_offer).strip()
        if (account_id, candidate) in self._items:
            return candidate
        return self._offer_to_sku.get((account_id, candidate), candidate)

    def add_line_movement(
        self,
        *,
        account_id: str,
        marketplace: str,
        sku: str,
        offer_id: str = "",
        title: str = "",
        sales_qty: int = 0,
        returns_qty: int = 0,
        sales_rub: float = 0.0,
        returns_rub: float = 0.0,
        commission_rub: float = 0.0,
        acquiring_rub: float = 0.0,
        logistics_rub: float = 0.0,
        reverse_logistics_rub: float = 0.0,
        storage_rub: float = 0.0,
        other_mp_fees_rub: float = 0.0,
    ) -> float:
        """Apply a single item movement in O(1) time and return its exact net delta."""
        resolved_sku = self.resolve_sku(account_id, sku or offer_id)
        acc = self.register_card(
            account_id=account_id,
            marketplace=marketplace,
            sku=resolved_sku,
            offer_id=offer_id,
            title=title,
        )
        acc.sales_qty += int(sales_qty)
        acc.returns_qty += int(returns_qty)
        acc.sales_rub += float(sales_rub)
        acc.returns_rub += abs(float(returns_rub))
        acc.commission_rub += float(commission_rub)
        acc.acquiring_rub += float(acquiring_rub)
        acc.logistics_rub += float(logistics_rub)
        acc.reverse_logistics_rub += float(reverse_logistics_rub)
        acc.storage_rub += float(storage_rub)
        acc.other_mp_fees_rub += float(other_mp_fees_rub)

        delta = (
            float(sales_rub)
            - abs(float(returns_rub))
            + float(commission_rub)
            + float(acquiring_rub)
            + float(logistics_rub)
            + float(reverse_logistics_rub)
            + float(storage_rub)
            + float(other_mp_fees_rub)
        )
        self._running_attributed_net += delta
        return delta

    def process_accrual_operation(
        self,
        *,
        account_id: str,
        marketplace: str,
        total_operation_amount: float,
        line_items: Iterable[Mapping[str, Any]],
    ) -> float:
        """Process one accrual operation in O(k) where k is items in the posting (not O(S))."""
        attributed_delta = 0.0
        for item in line_items:
            attributed_delta += self.add_line_movement(
                account_id=account_id,
                marketplace=marketplace,
                sku=str(item.get("sku") or ""),
                offer_id=str(item.get("offer_id") or ""),
                title=str(item.get("title") or ""),
                sales_qty=int(item.get("sales_qty") or 0),
                returns_qty=int(item.get("returns_qty") or 0),
                sales_rub=float(item.get("sales_rub") or 0.0),
                returns_rub=float(item.get("returns_rub") or 0.0),
                commission_rub=float(item.get("commission_rub") or 0.0),
                acquiring_rub=float(item.get("acquiring_rub") or 0.0),
                logistics_rub=float(item.get("logistics_rub") or 0.0),
                reverse_logistics_rub=float(item.get("reverse_logistics_rub") or 0.0),
                storage_rub=float(item.get("storage_rub") or 0.0),
                other_mp_fees_rub=float(item.get("other_mp_fees_rub") or 0.0),
            )
        remainder = float(total_operation_amount) - attributed_delta
        if abs(remainder) >= 0.005:
            self._unallocated_mp_by_account[account_id] += remainder
        return attributed_delta

    def add_unallocated_mp_fee(self, account_id: str, amount_rub: float) -> None:
        """Record an account-level marketplace fee/compensation not tied to a single SKU."""
        self._unallocated_mp_by_account[account_id] += float(amount_rub)

    def add_sku_ad_cost(
        self,
        *,
        account_id: str,
        marketplace: str,
        sku: str,
        cost_rub: float,
        offer_id: str = "",
    ) -> None:
        """Attribute direct SKU advertising spend in O(1)."""
        resolved_sku = self.resolve_sku(account_id, sku or offer_id)
        acc = self.register_card(
            account_id=account_id,
            marketplace=marketplace,
            sku=resolved_sku,
            offer_id=offer_id,
        )
        acc.direct_ad_cost_rub += abs(float(cost_rub))

    def add_unallocated_ad_cost(self, account_id: str, cost_rub: float) -> None:
        """Record campaign ad spend that could not be attributed to a specific SKU."""
        self._unallocated_ad_by_account[account_id] += abs(float(cost_rub))

    def finalize(
        self,
        *,
        indirect_expenses_rub: float = 0.0,
        tax_by_account: Mapping[str, float] | None = None,
        tax_status: str = "disabled",
        tax_enabled: bool = False,
        merge_accounts: bool = False,
    ) -> ArticleEconomicsReport:
        """Single O(S log S) finalization pass to allocate overheads, taxes, and ABC classes."""
        taxes = dict(tax_by_account or {})
        active_accumulators = [
            acc
            for acc in self._items.values()
            if (
                acc.sales_qty > 0
                or acc.returns_qty > 0
                or abs(acc.sales_rub) > 0.005
                or abs(acc.total_mp_fees_rub) > 0.005
                or acc.direct_ad_cost_rub > 0.005
            )
        ]

        # 1. Compute revenue weights per account and globally in O(S)
        account_revenue: defaultdict[str, float] = defaultdict(float)
        account_counts: defaultdict[str, int] = defaultdict(int)
        for acc in active_accumulators:
            rev = max(0.0, acc.net_revenue_rub)
            account_revenue[acc.account_id] += rev
            account_counts[acc.account_id] += 1

        total_org_revenue = sum(account_revenue.values())
        total_active_count = len(active_accumulators)

        def _account_share(acc: ArticleAccumulator) -> float:
            acct_rev = account_revenue[acc.account_id]
            if acct_rev > 0:
                return max(0.0, acc.net_revenue_rub) / acct_rev
            cnt = account_counts[acc.account_id]
            return (1.0 / cnt) if cnt > 0 else 0.0

        def _org_share(acc: ArticleAccumulator) -> float:
            if total_org_revenue > 0:
                return max(0.0, acc.net_revenue_rub) / total_org_revenue
            return (1.0 / total_active_count) if total_active_count > 0 else 0.0

        # 2. Build finalized rows per (account_id, sku)
        missing_cost_offers: set[str] = set()
        raw_rows: list[ArticleEconomicsRow] = []

        for acc in active_accumulators:
            acct_w = _account_share(acc)
            org_w = _org_share(acc)

            alloc_mp_overhead = self._unallocated_mp_by_account.get(acc.account_id, 0.0) * acct_w
            net_accrued = acc.net_accrued_before_unallocated_rub + alloc_mp_overhead

            alloc_ad = self._unallocated_ad_by_account.get(acc.account_id, 0.0) * acct_w
            total_ad = acc.direct_ad_cost_rub + alloc_ad

            has_activity = acc.sales_qty > 0 or acc.returns_qty > 0
            cost_missing = has_activity and (acc.cost_price_rub is None or acc.cost_price_rub <= 0)
            if cost_missing:
                missing_cost_offers.add(acc.offer_id or acc.sku)

            unit_cost = (
                acc.cost_price_rub if (acc.cost_price_rub and acc.cost_price_rub > 0) else None
            )
            cogs = (unit_cost * acc.net_qty) if unit_cost is not None else 0.0

            gross_profit = net_accrued - cogs
            alloc_indirect = float(indirect_expenses_rub) * org_w
            operating_profit = gross_profit - total_ad - alloc_indirect

            # Strictly scope tax to its target account_id (Fixes Copilot #10)
            acct_tax_pool = abs(float(taxes.get(acc.account_id, 0.0)))
            alloc_tax = acct_tax_pool * acct_w
            net_profit = operating_profit - alloc_tax

            net_rev = acc.net_revenue_rub
            margin_pct = round((net_profit / net_rev) * 100.0, 2) if net_rev > 0 else 0.0
            markup_pct = round((net_profit / cogs) * 100.0, 2) if cogs > 0 else None

            raw_rows.append(
                ArticleEconomicsRow(
                    marketplace=acc.marketplace,
                    account_id=acc.account_id,
                    sku=acc.sku,
                    offer_id=acc.offer_id or acc.sku,
                    title=acc.title,
                    image_url=acc.image_url,
                    sales_qty=acc.sales_qty,
                    returns_qty=acc.returns_qty,
                    net_qty=acc.net_qty,
                    sales_rub=round(acc.sales_rub, 2),
                    returns_rub=round(abs(acc.returns_rub), 2),
                    net_revenue_rub=round(net_rev, 2),
                    commission_rub=round(acc.commission_rub, 2),
                    acquiring_rub=round(acc.acquiring_rub, 2),
                    logistics_rub=round(acc.logistics_rub, 2),
                    reverse_logistics_rub=round(acc.reverse_logistics_rub, 2),
                    storage_rub=round(acc.storage_rub, 2),
                    other_mp_fees_rub=round(acc.other_mp_fees_rub, 2),
                    allocated_mp_overhead_rub=round(alloc_mp_overhead, 2),
                    net_accrued_rub=round(net_accrued, 2),
                    unit_cost_rub=round(unit_cost, 2) if unit_cost is not None else None,
                    cogs_rub=round(cogs, 2),
                    missing_cost=cost_missing,
                    direct_ad_cost_rub=round(acc.direct_ad_cost_rub, 2),
                    allocated_ad_cost_rub=round(alloc_ad, 2),
                    total_ad_cost_rub=round(total_ad, 2),
                    gross_profit_rub=round(gross_profit, 2),
                    allocated_indirect_expenses_rub=round(alloc_indirect, 2),
                    operating_profit_rub=round(operating_profit, 2),
                    allocated_tax_rub=round(alloc_tax, 2),
                    net_profit_rub=round(net_profit, 2),
                    margin_pct=margin_pct,
                    markup_pct=markup_pct,
                )
            )

        rows = _merge_across_accounts(raw_rows) if merge_accounts else raw_rows
        classified = _assign_abc_classes(rows)

        return ArticleEconomicsReport(
            items=classified,
            missing_cost_offers=sorted(missing_cost_offers),
            tax_status=tax_status,
            tax_enabled=tax_enabled,
            total_revenue_rub=round(sum(r.net_revenue_rub for r in classified), 2),
            total_net_accrued_rub=round(sum(r.net_accrued_rub for r in classified), 2),
            total_cogs_rub=round(sum(r.cogs_rub for r in classified), 2),
            total_ad_cost_rub=round(sum(r.total_ad_cost_rub for r in classified), 2),
            total_indirect_expenses_rub=round(
                sum(r.allocated_indirect_expenses_rub for r in classified), 2
            ),
            total_tax_rub=round(sum(r.allocated_tax_rub for r in classified), 2),
            total_net_profit_rub=round(sum(r.net_profit_rub for r in classified), 2),
        )


def _merge_across_accounts(rows: list[ArticleEconomicsRow]) -> list[ArticleEconomicsRow]:
    """Optional post-calculation aggregation by offer_id AFTER per-account COGS & tax."""
    grouped: dict[tuple[str, str], list[ArticleEconomicsRow]] = defaultdict(list)
    for row in rows:
        grouped[(row.marketplace, row.offer_id or row.sku)].append(row)

    merged: list[ArticleEconomicsRow] = []
    for (marketplace, offer_key), group in grouped.items():
        if len(group) == 1:
            merged.append(group[0])
            continue
        first = group[0]
        sales_qty = sum(r.sales_qty for r in group)
        returns_qty = sum(r.returns_qty for r in group)
        net_qty = sales_qty - returns_qty
        net_rev = sum(r.net_revenue_rub for r in group)
        cogs = sum(r.cogs_rub for r in group)
        net_profit = sum(r.net_profit_rub for r in group)
        merged.append(
            ArticleEconomicsRow(
                marketplace=marketplace,
                account_id="all",
                sku=first.sku,
                offer_id=offer_key,
                title=next((r.title for r in group if r.title), ""),
                image_url=next((r.image_url for r in group if r.image_url), None),
                sales_qty=sales_qty,
                returns_qty=returns_qty,
                net_qty=net_qty,
                sales_rub=round(sum(r.sales_rub for r in group), 2),
                returns_rub=round(sum(r.returns_rub for r in group), 2),
                net_revenue_rub=round(net_rev, 2),
                commission_rub=round(sum(r.commission_rub for r in group), 2),
                acquiring_rub=round(sum(r.acquiring_rub for r in group), 2),
                logistics_rub=round(sum(r.logistics_rub for r in group), 2),
                reverse_logistics_rub=round(sum(r.reverse_logistics_rub for r in group), 2),
                storage_rub=round(sum(r.storage_rub for r in group), 2),
                other_mp_fees_rub=round(sum(r.other_mp_fees_rub for r in group), 2),
                allocated_mp_overhead_rub=round(sum(r.allocated_mp_overhead_rub for r in group), 2),
                net_accrued_rub=round(sum(r.net_accrued_rub for r in group), 2),
                unit_cost_rub=(
                    round(cogs / net_qty, 2) if net_qty > 0 and cogs > 0 else first.unit_cost_rub
                ),
                cogs_rub=round(cogs, 2),
                missing_cost=any(r.missing_cost for r in group),
                direct_ad_cost_rub=round(sum(r.direct_ad_cost_rub for r in group), 2),
                allocated_ad_cost_rub=round(sum(r.allocated_ad_cost_rub for r in group), 2),
                total_ad_cost_rub=round(sum(r.total_ad_cost_rub for r in group), 2),
                gross_profit_rub=round(sum(r.gross_profit_rub for r in group), 2),
                allocated_indirect_expenses_rub=round(
                    sum(r.allocated_indirect_expenses_rub for r in group), 2
                ),
                operating_profit_rub=round(sum(r.operating_profit_rub for r in group), 2),
                allocated_tax_rub=round(sum(r.allocated_tax_rub for r in group), 2),
                net_profit_rub=round(net_profit, 2),
                margin_pct=round((net_profit / net_rev) * 100.0, 2) if net_rev > 0 else 0.0,
                markup_pct=round((net_profit / cogs) * 100.0, 2) if cogs > 0 else None,
            )
        )
    return merged


def _assign_abc_classes(rows: list[ArticleEconomicsRow]) -> list[ArticleEconomicsRow]:
    """Assign ABC classes by net revenue and by net profit in O(S log S)."""
    if not rows:
        return []

    def _classify(metric_fn: Any) -> dict[tuple[str, str, str], str]:
        ordered = sorted(
            rows,
            key=lambda r: (max(0.0, float(metric_fn(r))), r.net_revenue_rub),
            reverse=True,
        )
        total = sum(max(0.0, float(metric_fn(r))) for r in ordered)
        classes: dict[tuple[str, str, str], str] = {}
        cumulative = 0.0
        for r in ordered:
            key = (r.marketplace, r.account_id, r.sku)
            val = max(0.0, float(metric_fn(r)))
            if total <= 0 or val <= 0:
                classes[key] = "C"
                continue
            prior_cumulative = cumulative
            cumulative += val / total
            if prior_cumulative < 0.80:
                classes[key] = "A"
            elif prior_cumulative < 0.95:
                classes[key] = "B"
            else:
                classes[key] = "C"
        return classes

    rev_abc = _classify(lambda r: r.net_revenue_rub)
    prof_abc = _classify(lambda r: r.net_profit_rub)

    result = [
        ArticleEconomicsRow(
            **{
                **r.__dict__,
                "abc_revenue_class": rev_abc[(r.marketplace, r.account_id, r.sku)],
                "abc_profit_class": prof_abc[(r.marketplace, r.account_id, r.sku)],
            }
        )
        for r in rows
    ]
    return sorted(result, key=lambda r: (r.net_revenue_rub, r.net_profit_rub), reverse=True)
