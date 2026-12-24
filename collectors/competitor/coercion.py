"""Safe monetary and numeric coercion helpers for public marketplace parsers.

Adapted from Vladimir-Human/ru-marketplace-mcp (MIT License):
- Never fabricates 0.0 or negative prices.
- Refuses ambiguous multi-number blobs ('1 999 2 999', '1 999 ₽ 2 999 ₽').
- Refuses non-price decoy qualifiers (instalments, cashback, bonuses, discounts).
- Converts WB kopecks explicitly without heuristic thresholds.
"""

from __future__ import annotations

import math
import re
from typing import Any

# Text markers for numbers that are NOT a product price (instalments, bonuses,
# discounts, delivery, customs, reviews). "от" ("from") is intentionally allowed.
DECOY_MARKERS: tuple[str, ...] = (
    "мес",
    "долями",
    "сплит",
    "частями",
    "рассрочк",
    "бонус",
    "балл",
    "кэшбэк",
    "кешбэк",
    "cashback",
    "трейд-ин",
    "trade-in",
    "пункт",
    "отзыв",
    "пошлин",
    "тамож",
    "доставк",
    "выгод",
    "скидк",
    "%",
)

_WHITESPACE_RE = re.compile(r"[\s\u00a0\u2009\u202f]+")
_CURRENCY_RE = re.compile(r"(?:₽|ру\u0431\.?|rub|р\.?)(?=\s|$)", re.IGNORECASE)
_LEADING_FROM_RE = re.compile(r"^\s*от\s+", re.IGNORECASE)
_MAGNITUDE_SUFFIX_RE = re.compile(r"\d\s*(?:[kKmMкКмМ]|тыс\.?|млн\.?|万)\b")
# Valid single number: either ungrouped digits, or properly grouped by 3 digits
# after an initial 1-3 digit group, with an optional 1-2 digit decimal part.
_SINGLE_PRICE_RE = re.compile(r"^(?:\d{1,3}(?: \d{3})+|\d+)(?:[.,]\d{1,2})?$")


def _parse_money_string(raw: str) -> float | None:
    text = raw.strip()
    if not text:
        return None
    lowered = text.lower()
    if any(marker in lowered for marker in DECOY_MARKERS):
        return None
    if _MAGNITUDE_SUFFIX_RE.search(text):
        return None

    # Normalize spaces (NBSP, thin space, narrow NBSP -> ASCII space)
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    cleaned = _LEADING_FROM_RE.sub("", cleaned).strip()
    cleaned = _CURRENCY_RE.sub("", cleaned).strip()

    # Reject negative signs or ranges like "1 999 - 2 999"
    if not cleaned or any(ch in cleaned for ch in ("-", "\u2013", "\u2014", "/", "\u00d7")):
        return None

    # Must match exactly ONE properly grouped number; multi-number blobs like
    # "1 999 2 999" or 3-digit fractions like "3 983.999" are rejected.
    if not _SINGLE_PRICE_RE.match(cleaned):
        return None

    numeric = cleaned.replace(" ", "").replace(",", ".")
    try:
        value = float(numeric)
    except ValueError, OverflowError:
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return round(value, 2)


def coerce_price(value: Any) -> float | None:
    """Coerce an int/float/display string to positive float rubles, or None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            val = float(value)
        except OverflowError:
            return None
        return round(val, 2) if (math.isfinite(val) and val > 0) else None
    if isinstance(value, str):
        return _parse_money_string(value)
    return None


def kopecks_to_rub(value: Any) -> float | None:
    """Convert an integer/numeric kopeck value (WB API) to positive float rubles."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            val = float(value)
        except OverflowError:
            return None
        if not math.isfinite(val) or val <= 0:
            return None
        return round(val / 100.0, 2)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            val = float(int(stripped))
            return round(val / 100.0, 2) if val > 0 else None
    return None
