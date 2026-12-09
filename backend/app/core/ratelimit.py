"""In-memory rate limiter: a token bucket per client IP and endpoint class.

Buckets are kept per client so one noisy caller cannot exhaust the budget of
everybody else. The proxy rewrites ``X-Forwarded-For`` to the real client address
and uvicorn runs with ``--proxy-headers``, so ``request.client`` is the end user.
nginx applies an additional coarse limit in front of the backend.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from threading import Lock

from app.core.config import Settings
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

_EXEMPT_PATHS = frozenset({"/", "/health", "/ready", "/metrics"})
_ADMIN_PREFIXES = (
    "/api/v1/admin",
    "/api/v1/organizations",
    "/api/v1/integrations",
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
)
# password guessing: sign-in attempts get their own, much smaller bucket per client
LOGIN_PATH = "/api/v1/auth/login"
LOGIN_PATHS = frozenset({LOGIN_PATH, "/api/v1/auth/setup", "/api/v1/auth/recover"})
LOGIN_RATE_LIMIT = "10/minute"
MAX_TRACKED_CLIENTS = 10_000
_PERIOD_SECONDS: dict[str, float] = {
    "s": 1.0,
    "sec": 1.0,
    "second": 1.0,
    "seconds": 1.0,
    "m": 60.0,
    "min": 60.0,
    "minute": 60.0,
    "minutes": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "hour": 3600.0,
    "hours": 3600.0,
    "d": 86400.0,
    "day": 86400.0,
    "days": 86400.0,
}


class TokenBucket:
    def __init__(self, rate: float, burst: int) -> None:
        self.rate = rate
        self.burst = burst
        self.tokens = float(burst)
        self.last_refill = time.monotonic()
        self._lock = Lock()

    def consume_with_retry(self, tokens: float = 1.0) -> tuple[bool, int]:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self.last_refill
            self.tokens = min(float(self.burst), self.tokens + elapsed * self.rate)
            self.last_refill = now
            if self.tokens >= tokens:
                self.tokens -= tokens
                return True, 0
            if self.rate <= 0:
                return False, 60
            wait_seconds = math.ceil((tokens - self.tokens) / self.rate)
            return False, max(1, wait_seconds)

    def consume(self, tokens: float = 1.0) -> bool:
        allowed, _ = self.consume_with_retry(tokens)
        return allowed


class ClientBuckets:
    """Bounded LRU of per-client token buckets."""

    def __init__(self, rate: float, burst: int, max_clients: int = MAX_TRACKED_CLIENTS) -> None:
        self.rate = rate
        self.burst = burst
        self.max_clients = max_clients
        self._buckets: OrderedDict[str, TokenBucket] = OrderedDict()
        self._lock = Lock()

    def consume_with_retry(self, client_key: str) -> tuple[bool, int]:
        with self._lock:
            bucket = self._buckets.get(client_key)
            if bucket is None:
                bucket = TokenBucket(self.rate, self.burst)
                self._buckets[client_key] = bucket
                if len(self._buckets) > self.max_clients:
                    self._buckets.popitem(last=False)
            else:
                self._buckets.move_to_end(client_key)
        return bucket.consume_with_retry()

    def consume(self, client_key: str) -> bool:
        allowed, _ = self.consume_with_retry(client_key)
        return allowed


def _parse_rate_limit(spec: str) -> tuple[float, int]:
    parts = spec.strip().split("/")
    burst = int(parts[0])
    unit = parts[1].strip().lower() if len(parts) > 1 else "minute"
    seconds = _PERIOD_SECONDS.get(unit, 60.0)
    return burst / seconds, burst


def setup_rate_limiter(app: FastAPI, settings: Settings) -> None:
    public_buckets = ClientBuckets(*_parse_rate_limit(settings.rate_limit_per_minute))
    admin_buckets = ClientBuckets(*_parse_rate_limit(settings.admin_rate_limit_per_minute))
    login_buckets = ClientBuckets(*_parse_rate_limit(LOGIN_RATE_LIMIT))

    class RateLimitMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
            path = request.url.path

            if path in _EXEMPT_PATHS or path.startswith(("/health/", "/ui/")):
                return await call_next(request)

            is_admin = path.startswith(_ADMIN_PREFIXES)
            buckets = admin_buckets if is_admin else public_buckets
            bucket_key = "admin" if is_admin else "public"
            if path in LOGIN_PATHS:
                buckets, bucket_key = login_buckets, "login"
            client_key = request.client.host if request.client else "unknown"

            allowed, retry_after = buckets.consume_with_retry(client_key)
            if not allowed:
                message = f"rate limit exceeded for {bucket_key} endpoint"
                # Exceptions raised in BaseHTTPMiddleware bypass the app's exception
                # handlers, so the standard error envelope is built here.
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": message,
                        "error": {"code": "rate_limited", "message": message, "details": []},
                    },
                    headers={"Retry-After": str(retry_after)},
                )

            return await call_next(request)

    app.add_middleware(RateLimitMiddleware)
