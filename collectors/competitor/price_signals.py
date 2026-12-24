"""Deterministic fake-discount and SERP price-outlier detectors.

Adapted from Vladimir-Human/ru-marketplace-mcp (MIT License).
Pure offline math over observed price history and search offers across
Wildberries, Ozon, Yandex Market, and mixed batches.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class FakeDiscountAssessment:
    current_price_rub: float
    claimed_old_price_rub: float | None
    history_samples: int
    historical_median_rub: float | None
    historical_max_rub: float | None
    historical_min_rub: float | None
    is_inflated_old_price: bool
    real_discount_vs_median_pct: float | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_fake_discount(
    *,
    current_price_rub: float,
    claimed_old_price_rub: float | None,
    historical_prices_rub: Sequence[float],
) -> FakeDiscountAssessment:
    """Compare claimed crossed-out price against historical observed regular prices.

    Flags ``is_inflated_old_price=True`` when the claimed old price is more than
    15% higher than the highest price actually observed in history (with >= 3 samples).
    """
    valid_history = [float(p) for p in historical_prices_rub if p and p > 0]
    if not valid_history:
        return FakeDiscountAssessment(
            current_price_rub=round(current_price_rub, 2),
            claimed_old_price_rub=round(claimed_old_price_rub, 2)
            if claimed_old_price_rub
            else None,
            history_samples=0,
            historical_median_rub=None,
            historical_max_rub=None,
            historical_min_rub=None,
            is_inflated_old_price=False,
            real_discount_vs_median_pct=None,
            reason="insufficient_history",
        )

    med = round(float(statistics.median(valid_history)), 2)
    hmax = round(max(valid_history), 2)
    hmin = round(min(valid_history), 2)
    real_disc = round((1.0 - current_price_rub / med) * 100.0, 2) if med > 0 else None

    if not claimed_old_price_rub or claimed_old_price_rub <= current_price_rub:
        return FakeDiscountAssessment(
            current_price_rub=round(current_price_rub, 2),
            claimed_old_price_rub=round(claimed_old_price_rub, 2)
            if claimed_old_price_rub
            else None,
            history_samples=len(valid_history),
            historical_median_rub=med,
            historical_max_rub=hmax,
            historical_min_rub=hmin,
            is_inflated_old_price=False,
            real_discount_vs_median_pct=real_disc,
            reason="no_claimed_discount",
        )

    if len(valid_history) < 3:
        return FakeDiscountAssessment(
            current_price_rub=round(current_price_rub, 2),
            claimed_old_price_rub=round(claimed_old_price_rub, 2),
            history_samples=len(valid_history),
            historical_median_rub=med,
            historical_max_rub=hmax,
            historical_min_rub=hmin,
            is_inflated_old_price=False,
            real_discount_vs_median_pct=real_disc,
            reason="insufficient_history",
        )

    if claimed_old_price_rub > hmax * 1.15:
        return FakeDiscountAssessment(
            current_price_rub=round(current_price_rub, 2),
            claimed_old_price_rub=round(claimed_old_price_rub, 2),
            history_samples=len(valid_history),
            historical_median_rub=med,
            historical_max_rub=hmax,
            historical_min_rub=hmin,
            is_inflated_old_price=True,
            real_discount_vs_median_pct=real_disc,
            reason="claimed_old_price_exceeds_observed_max",
        )

    return FakeDiscountAssessment(
        current_price_rub=round(current_price_rub, 2),
        claimed_old_price_rub=round(claimed_old_price_rub, 2),
        history_samples=len(valid_history),
        historical_median_rub=med,
        historical_max_rub=hmax,
        historical_min_rub=hmin,
        is_inflated_old_price=False,
        real_discount_vs_median_pct=real_disc,
        reason="consistent_with_history",
    )


def detect_price_outliers(
    offers: Sequence[dict[str, Any]],
    *,
    price_key: str = "price_rub",
    low_ratio_threshold: float = 0.25,
) -> dict[str, Any]:
    """Identify abnormally cheap outlier offers (e.g. accessories in a device SERP).

    Returns median price, list of outlier indices, and safest ``cheapest_comparable``.
    """
    valid: list[tuple[int, float, dict[str, Any]]] = []
    for idx, offer in enumerate(offers):
        raw = offer.get(price_key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
            valid.append((idx, float(raw), offer))

    if len(valid) < 3:
        cheapest = min(valid, key=lambda x: x[1])[2] if valid else None
        return {
            "median_price_rub": valid[0][1] if valid else None,
            "outlier_indices": [],
            "cheapest_comparable": cheapest,
        }

    median_price = round(float(statistics.median(v[1] for v in valid)), 2)
    threshold = median_price * low_ratio_threshold
    outlier_indices = [idx for idx, price, _ in valid if price < threshold]
    comparable = [item for item in valid if item[1] >= threshold]
    cheapest_comparable = (
        min(comparable, key=lambda x: x[1])[2] if comparable else min(valid, key=lambda x: x[1])[2]
    )

    return {
        "median_price_rub": median_price,
        "outlier_indices": outlier_indices,
        "cheapest_comparable": cheapest_comparable,
    }
