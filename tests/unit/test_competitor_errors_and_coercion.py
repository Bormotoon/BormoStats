"""Unit tests for competitor error taxonomy, safe price coercion, and polite pacing."""

from __future__ import annotations

import pytest

from collectors.competitor.coercion import coerce_price, kopecks_to_rub
from collectors.competitor.errors import (
    CompetitorErrorCode,
    CompetitorFetchError,
    classify_http_error,
)
from collectors.competitor.pacing import (
    PolitePacer,
    is_competitor_crawl_logging_enabled,
    is_competitor_parsing_enabled,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("3\u2009983\u2009₽", 3983.0),
        ("1 234,56 ₽", 1234.56),
        ("от 5 751 ₽", 5751.0),
        (49.9, 49.9),
        (100, 100.0),
        ("75 ₽", 75.0),
    ],
)
def test_coerce_price_valid(raw: object, expected: float) -> None:
    assert coerce_price(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        True,
        False,
        0,
        -10,
        "0 ₽",
        "1 999 2 999",
        "1 999 ₽ 2 999 ₽",
        "3 983.999",
        "от 5 751 ₽/ мес.",
        "выгода 5 000 ₽",
        "скидка 30%",
        "1.2K",
        "12万",
        "1 000 - 2 000 ₽",
        float("inf"),
        float("nan"),
    ],
)
def test_coerce_price_rejects_invalid_and_ambiguous(raw: object) -> None:
    assert coerce_price(raw) is None


def test_kopecks_to_rub_handles_sub_100_rub_items() -> None:
    # 5900 kopecks = 59.00 RUB (old >100 heuristic broke small prices)
    assert kopecks_to_rub(5900) == 59.0
    assert kopecks_to_rub(99) == 0.99
    assert kopecks_to_rub(129900) == 1299.0
    assert kopecks_to_rub(0) is None
    assert kopecks_to_rub(-500) is None
    assert kopecks_to_rub(True) is None


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym"])
def test_classify_http_error_parity(mp: str) -> None:
    assert (
        classify_http_error(marketplace=mp, status_code=429).code
        == CompetitorErrorCode.RATE_LIMITED
    )
    assert (
        classify_http_error(marketplace=mp, status_code=404).code == CompetitorErrorCode.NOT_FOUND
    )
    assert (
        classify_http_error(
            marketplace=mp, status_code=403, body_preview="<html>SmartCaptcha</html>"
        ).code
        == CompetitorErrorCode.CHALLENGE_REQUIRED
    )
    assert (
        classify_http_error(marketplace=mp, status_code=403, body_preview="Forbidden").code
        == CompetitorErrorCode.TRANSPORT_DOWN
    )


def test_polite_pacer_halts_on_block_and_enforces_budget() -> None:
    pacer = PolitePacer(marketplace="ozon", min_gap_seconds=0.0, jitter_seconds=0.0, max_requests=2)
    pacer.before_request()
    pacer.record_error(
        CompetitorFetchError(
            CompetitorErrorCode.CHALLENGE_REQUIRED,
            "captcha",
            marketplace="ozon",
        )
    )
    assert pacer.halted is True
    with pytest.raises(CompetitorFetchError) as exc_info:
        pacer.before_request()
    assert exc_info.value.code == CompetitorErrorCode.CHALLENGE_REQUIRED

    pacer2 = PolitePacer(marketplace="wb", min_gap_seconds=0.0, jitter_seconds=0.0, max_requests=1)
    pacer2.before_request()
    with pytest.raises(CompetitorFetchError) as exc_info2:
        pacer2.before_request()
    assert exc_info2.value.code == CompetitorErrorCode.RATE_LIMITED


def test_feature_flags_default_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COMPETITOR_PARSING_ENABLED", raising=False)
    monkeypatch.delenv("COMPETITOR_CRAWL_LOGGING_ENABLED", raising=False)
    assert is_competitor_parsing_enabled() is False
    assert is_competitor_crawl_logging_enabled() is False

    monkeypatch.setenv("COMPETITOR_PARSING_ENABLED", "true")
    monkeypatch.setenv("COMPETITOR_CRAWL_LOGGING_ENABLED", "1")
    assert is_competitor_parsing_enabled() is True
    assert is_competitor_crawl_logging_enabled() is True
