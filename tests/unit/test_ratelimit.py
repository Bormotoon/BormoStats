from __future__ import annotations

from app.core.ratelimit import _ADMIN_PREFIXES, ClientBuckets, _parse_rate_limit


def test_buckets_are_per_client_and_bounded() -> None:
    buckets = ClientBuckets(rate=0.0, burst=2, max_clients=2)
    assert buckets.consume("a") and buckets.consume("a")
    assert not buckets.consume("a")
    # another client still has its own budget
    assert buckets.consume("b")
    buckets.consume("c")  # evicts the least recently used client ("a")
    assert buckets.consume("a")


def test_parse_rate_limit_supports_second_minute_hour() -> None:
    assert _parse_rate_limit("10/second") == (10.0, 10)
    assert _parse_rate_limit("60/minute") == (1.0, 60)
    assert _parse_rate_limit("3600/hour") == (1.0, 3600)


def test_consume_with_retry_returns_dynamic_retry_after() -> None:
    buckets = ClientBuckets(rate=0.5, burst=1, max_clients=10)
    assert buckets.consume_with_retry("a") == (True, 0)
    allowed, retry_after = buckets.consume_with_retry("a")
    assert allowed is False
    assert 1 <= retry_after <= 2


def test_sensitive_paths_in_admin_prefixes() -> None:
    for path in (
        "/api/v1/auth/password",
        "/api/v1/users",
        "/api/v1/marketplace-credentials",
        "/api/v1/bidder",
        "/api/v1/repricer",
        "/api/v1/sync",
        "/api/v1/pricing",
        "/api/v1/costs",
        "/api/v1/ai",
        "/api/v1/reviews",
    ):
        assert path.startswith(_ADMIN_PREFIXES)
