"""Local guardrails. No undocumented provider quota is assumed."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Any
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Policy:
    api: str
    group: str
    operation: str
    kind: str = "read"
    interval_ms: int = 1000

    def rules(self) -> dict[str, tuple[int, int, int, int]]:
        # Shared protective window, then an independent per-operation limit.
        return {"api": (60, 60000, 0, 4), self.operation: (60, 60000, self.interval_ms, 1)}


REGISTRY: dict[tuple[str, str, str], Policy] = {}


def register(
    api: str, group: str, method: str, paths: str, kind: str = "read", interval: int = 1000
) -> None:
    for path in paths.split():
        REGISTRY[api, method, path] = Policy(api, group, method + ":" + path, kind, interval)


register("seller", "stocks", "POST", "/v1/analytics/stocks", interval=60000)
register(
    "seller",
    "stocks",
    "POST",
    "/v4/product/info/stocks /v2/warehouse/list /v1/product/info/warehouse/stocks",
)
register("seller", "orders", "POST", "/v4/posting/fbs/list /v3/posting/fbo/list")
register(
    "seller",
    "finance",
    "POST",
    "/v1/finance/accrual/by-day /v1/finance/accrual/types /v1/finance/balance "
    "/v2/finance/realization /v1/finance/products/buyout",
)
register(
    "seller",
    "catalog",
    "POST",
    "/v3/product/list /v3/product/info/list /v4/product/info/attributes /v5/product/info/prices",
)
register("seller", "reviews", "POST", "/v1/review/list")
register(
    "seller",
    "writes",
    "POST",
    "/v1/product/import/prices /v2/products/stocks /v1/review/comment/create",
    "write",
)
register("performance", "ads", "POST", "/api/client/token", "token")
register(
    "performance",
    "ads",
    "GET",
    "/api/client/campaign /api/client/statistics/daily/json /api/client/statistics/report",
)
register("performance", "ads", "GET", "/api/client/statistics/{id}", "poll", 5000)
register("performance", "ads", "POST", "/api/client/statistics/json", "create", 60000)
register(
    "performance",
    "writes",
    "POST",
    "/api/client/campaign/{id}/activate /api/client/campaign/{id}/deactivate",
    "write",
)
register("performance", "writes", "PUT", "/api/client/campaign/{id}/products", "write")
register(
    "performance", "writes", "POST", "/api/client/campaign/{id}/search_promo/stop_words", "write"
)
register("performance", "writes", "PATCH", "/api/client/campaign/{id}", "write")


def lookup(api: str, method: str, path: str) -> Policy | None:
    path = urlsplit(path).path
    path = re.sub(r"^/api/client/campaign/[^/]+", "/api/client/campaign/{id}", path)
    if path not in ("/api/client/statistics/report", "/api/client/statistics/json"):
        path = re.sub(
            r"^/api/client/statistics/[a-zA-Z0-9_-]+$", "/api/client/statistics/{id}", path
        )
    policy = REGISTRY.get((api, method.upper(), path))
    if policy and api == "seller" and path == "/v1/analytics/stocks":
        seconds = int(os.getenv("OZON_STOCKS_INTERVAL_SECONDS", "60"))
        if seconds < 1:
            raise ValueError("Invalid Ozon stocks interval")
        return replace(policy, interval_ms=seconds * 1000)
    return policy


def owner_key(owner: Any) -> str:
    return sha256(str(owner).encode()).hexdigest() if owner else ""


def mode(group: str, owner: Any = None, *, scope: str | None = None) -> str:
    scope = scope if scope is not None else owner_key(owner)
    allowed = os.getenv("OZON_QUOTA_OWNER_KEYS")
    if allowed is not None and (not scope or scope not in {v.strip() for v in allowed.split(",")}):
        return "legacy"
    selected = os.environ.get(
        "OZON_QUOTA_" + group.upper(), os.environ.get("OZON_QUOTA_MODE", "legacy")
    )
    return selected if selected in ("legacy", "shadow", "enforce", "pause") else "pause"
