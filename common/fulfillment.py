"""Canonical fulfillment_model contract across WB, Ozon, and Yandex Market."""

from __future__ import annotations

FULFILLMENT_FILTER_GROUPS: dict[str, tuple[str, ...]] = {
    "fbo": ("FBO", "FBW", "FBY"),
    "fbs": ("FBS",),
    "dbs": ("DBS", "RFBS", "DBW", "EXPRESS", "PICKUP", "EDBS"),
}

_CANONICAL_CODES = frozenset(code for codes in FULFILLMENT_FILTER_GROUPS.values() for code in codes)

_RAW_ALIASES: dict[str, str] = {
    "склад wb": "FBW",
    "склад вб": "FBW",
    "wb": "FBW",
    "fbw": "FBW",
    "fbo": "FBO",
    "fby": "FBY",
    "склад продавца": "FBS",
    "fbs": "FBS",
    "rfbs": "RFBS",
    "dbs": "DBS",
    "dbw": "DBW",
    "express": "EXPRESS",
    "pickup": "PICKUP",
    "edbs": "EDBS",
}


def expand_fulfillment_filter(filter_value: str | None) -> tuple[str, ...]:
    """Validate and expand UI/API filter ('', 'fbo', 'fbs', 'dbs') into canonical DB codes."""
    if filter_value is None:
        return ()
    key = filter_value.strip().lower()
    if not key:
        return ()
    if key not in FULFILLMENT_FILTER_GROUPS:
        raise ValueError(f"Unsupported fulfillment_model filter: {filter_value!r}")
    return FULFILLMENT_FILTER_GROUPS[key]


def normalize_fulfillment_model(raw: str | None, *, marketplace: str = "") -> str:
    """Normalize marketplace-specific fulfillment labels into canonical DB codes."""
    if raw is None:
        return ""
    cleaned = str(raw).strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered in _RAW_ALIASES:
        mapped = _RAW_ALIASES[lowered]
        if mapped == "FBO" and marketplace.strip().lower() == "wb":
            return "FBW"
        if mapped == "FBO" and marketplace.strip().lower() == "ym":
            return "FBY"
        return mapped
    upper = cleaned.upper()
    if upper in _CANONICAL_CODES:
        return upper
    return ""


def matches_fulfillment_filter(model: str | None, filter_value: str | None) -> bool:
    """Return True if a row's canonical model matches the requested filter group."""
    allowed = expand_fulfillment_filter(filter_value)
    if not allowed:
        return True
    norm = normalize_fulfillment_model(model)
    return bool(norm) and norm in allowed
