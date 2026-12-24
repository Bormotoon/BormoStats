"""Unit tests for deterministic review signals and fake-discount/outlier detectors."""

from __future__ import annotations

from collectors.competitor.price_signals import detect_price_outliers, evaluate_fake_discount
from collectors.competitor.review_signals import analyze_review_signals


def test_review_signals_detects_burst_duplicates_defects_and_negation() -> None:
    reviews = [
        # Burst day: 5 reviews on 2026-12-10 across WB, Ozon, YM (mixed mode)
        {
            "marketplace": "wb",
            "rating": 5,
            "text": "Отличный товар рекомендую всем покупателям брать",
            "created_at": "2026-12-10",
        },
        {
            "marketplace": "ozon",
            "rating": 5,
            "text": "Отличный товар рекомендую всем покупателям брать!",
            "created_at": "2026-12-10",
        },
        {"marketplace": "ym", "rating": 5, "text": "Супер", "created_at": "2026-12-10"},
        {"marketplace": "wb", "rating": 5, "text": "Ок", "created_at": "2026-12-10"},
        {
            "marketplace": "ozon",
            "rating": 5,
            "text": "Без брака, дефектов нет, отличная вещь",
            "created_at": "2026-12-10",
        },
        # Baseline days
        {
            "marketplace": "wb",
            "rating": 1,
            "text": "Пришел явный брак, корпус сломан и трещина",
            "created_at": "2026-12-01",
        },
        {
            "marketplace": "ozon",
            "rating": 2,
            "text": "Мятая коробка, упаковка порвана полностью",
            "created_at": "2026-12-02",
        },
        {
            "marketplace": "ym",
            "rating": 4,
            "text": "Нормально работает уже две недели",
            "created_at": "2026-12-03",
        },
    ]
    report = analyze_review_signals(reviews)
    assert report.sample_size == 8
    assert report.marketplaces == ("ozon", "wb", "ym")
    assert len(report.date_burst_windows) == 1
    assert report.date_burst_windows[0].date == "2026-12-10"
    assert report.duplicate_review_count == 2
    assert report.short_five_star_count == 2

    # "Без брака" must be ignored by negation guard, only the 1-star review counts
    broken = next(t for t in report.defect_topics if t.topic == "broken_or_defective")
    assert broken.mention_count == 1
    assert broken.low_rating_count == 1
    assert broken.review_indices == (5,)


def test_fake_discount_and_serp_outliers() -> None:
    inflated = evaluate_fake_discount(
        current_price_rub=1990.0,
        claimed_old_price_rub=4990.0,
        historical_prices_rub=[1950.0, 2000.0, 2050.0, 1990.0],
    )
    assert inflated.is_inflated_old_price is True
    assert inflated.reason == "claimed_old_price_exceeds_observed_max"

    honest = evaluate_fake_discount(
        current_price_rub=1500.0,
        claimed_old_price_rub=2100.0,
        historical_prices_rub=[2000.0, 2100.0, 2050.0, 1500.0],
    )
    assert honest.is_inflated_old_price is False
    assert honest.reason == "consistent_with_history"

    serp = [
        {"title": "USB cable", "price_rub": 500.0},
        {"title": "Phone 1", "price_rub": 65000.0},
        {"title": "Phone 2", "price_rub": 68000.0},
        {"title": "Phone 3", "price_rub": 71000.0},
    ]
    outliers = detect_price_outliers(serp)
    assert outliers["outlier_indices"] == [0]
    assert outliers["cheapest_comparable"]["title"] == "Phone 1"
