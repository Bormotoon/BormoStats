"""Finance categories shared by the collectors, the marts and the API.

Every marketplace money movement of a day is put into one category, signed from the
seller's point of view (income positive, charges negative), so that

    sales + returns + commission + acquiring + logistics + reverse_logistics + storage
    + acceptance + penalties + other = net_accrued

where ``net_accrued`` is what the marketplace adds to the seller's balance for the day
(Ozon ``total.accrued``, WB "Итого к оплате" of the realization report). Payouts to the
seller's bank account are not part of the accrual: they move money off the balance.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

_CENT = Decimal("0.01")


def allocate_amount(
    amount: Decimal,
    weights: list[Decimal],
    *,
    allow_equal_fallback: bool = False,
) -> list[Decimal]:
    """Allocate an amount proportionally with kopeck-exact remainder distribution.

    Negative weights are clamped to zero so signed returns never invert or distort
    the allocation. When the sum of positive weights is zero, returns all zeros
    unless ``allow_equal_fallback=True``. Any rounding remainder goes to the last
    index with positive weight.
    """
    if not weights:
        return []
    safe_weights = [max(Decimal(0), w) for w in weights]
    total = sum(safe_weights, Decimal(0))
    if total <= Decimal(0):
        if not allow_equal_fallback:
            return [Decimal("0.00")] * len(weights)
        safe_weights = [Decimal(1)] * len(weights)
        total = Decimal(len(safe_weights))
    parts = [(amount * w / total).quantize(_CENT, rounding=ROUND_HALF_UP) for w in safe_weights]
    last_positive = max(i for i, w in enumerate(safe_weights) if w > Decimal(0))
    parts[last_positive] += amount - sum(parts)
    return parts


FINANCE_CATEGORIES: tuple[str, ...] = (
    "sales",  # goods sold, at the seller's price
    "returns",  # goods returned by buyers, at the seller's price (negative)
    "commission",  # marketplace commission (net of commission refunded on returns)
    "acquiring",  # payment processing
    "logistics",  # delivery to the buyer, last mile, handover
    "reverse_logistics",  # returns and cancellations: carriage back, processing
    "storage",  # warehouse placement
    "acceptance",  # paid acceptance and inbound operations
    "penalties",  # fines
    "other",  # everything else, positive compensations included
)


# Specific services precede generic words such as "return" and "payment".
YM_FINANCE_RULES: tuple[tuple[str, str], ...] = (
    ("payouts", r"payout|выплат|перечисление продавцу"),
    (
        "reverse_logistics",
        r"reverse|return.*(delivery|logistic|processing)|возвратная логист|невыкуп",
    ),
    ("commission", r"commission|(^| )fee( |$)|размещен|комисс|скидка за лояльность"),
    ("acquiring", r"acquir|agency|payment_transfer|прием.*платеж|приём.*платеж|перевод.*платеж"),
    ("logistics", r"delivery|logistic|sorting|достав|складская обработка"),
    ("storage", r"storage|хранен"),
    ("acceptance", r"accept|приемк|приёмк"),
    ("penalties", r"penalt|штраф"),
    (
        "other",
        r"boost|буст|продвижение|продвижен",
    ),  # boost/promotion as other, checked before sales
    ("returns", r"return|возврат"),
    ("sales", r"sale|продаж|платеж покупателя|платёж покупателя"),
)


def classify_ym_netting_contour(
    transaction_source: str | None, payment_status: str | None
) -> tuple[str, str]:
    """Separate united-netting rows into money vs bonus vs cancelled_money contours.

    Returns (contour, bonus_status):
      - contour: "money" | "bonus" | "cancelled_money"
      - bonus_status: "confirmed_accrual" | "confirmed_netting" | "pending" | "cancelled" | ""
    """
    src = str(transaction_source or "").strip().lower()
    st = str(payment_status or "").strip().lower()

    accrual_sources = {
        "баллы за скидку маркета",
        "баллы за скидку яндекс плюс",
        "возврат баллов за скидку маркета",
        "возврат баллов за скидку яндекс плюс",
    }
    netting_sources = {
        "скидка за участие в совместных акциях",
        "возврат скидки за участие в совместных акциях",
    }
    if src in accrual_sources or "баллы за скидку" in src:
        if "не будет" in st:
            return "bonus", "cancelled"
        if "будет пополнен" in st:
            return "bonus", "pending"
        if "пополнен баланс" in st or "списан с баланса" in st:
            return "bonus", "confirmed_accrual"
        return "bonus", "other"
    if src in netting_sources or "совместных акциях" in src:
        if "не будет" in st:
            return "bonus", "cancelled"
        if "будет пополнен" in st:
            return "bonus", "pending"
        if "списан с баланса" in st or "пополнен баланс" in st:
            return "bonus", "confirmed_netting"
        return "bonus", "other"
    if st.startswith("справочно:"):
        if "не будет" in st:
            return "bonus", "cancelled"
        if "будет пополнен" in st:
            return "bonus", "pending"
        if "пополнен баланс" in st:
            return "bonus", "confirmed_accrual"
        if "списан с баланса" in st:
            return "bonus", "confirmed_netting"
        return "bonus", "other"

    if "из-за отмены заказа" in st:
        return "cancelled_money", ""
    return "money", ""


def classify_ym_finance(transaction_type: str | None, service_type: str | None) -> str:
    """Classify a signed money movement without changing its sign."""
    import re

    tx = str(transaction_type or "")
    svc = str(service_type or "")
    text = f"{svc} {tx}".strip().lower()
    # Boost/promotion must not be classified as sales - check specific boost patterns first
    if re.search(r"буст\s+продаж|продаж.*буст|boost.*продаж", text):
        return "other"
    return next(
        (category for category, pattern in YM_FINANCE_RULES if re.search(pattern, text)), "other"
    )
