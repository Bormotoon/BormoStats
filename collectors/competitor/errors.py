"""Normalized error taxonomy for public competitor marketplace collectors.

Adapted from Vladimir-Human/ru-marketplace-mcp (MIT License):
separates transport refusal (IP/WAF), human challenge (CAPTCHA),
degraded empty shells, and upstream parser/schema drift across WB, Ozon, and YM.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class CompetitorErrorCode(StrEnum):
    """Stable machine-readable failure codes for competitor collection."""

    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    TRANSPORT_DOWN = "transport_down"
    PARSER_DRIFT = "parser_drift"
    CHALLENGE_REQUIRED = "challenge_required"
    EMPTY_PRODUCT_SHELL = "empty_product_shell"
    NOT_FOUND = "not_found"
    BAD_REQUEST = "bad_request"

    @property
    def retryable(self) -> bool:
        return self in (
            CompetitorErrorCode.RATE_LIMITED,
            CompetitorErrorCode.TIMEOUT,
            CompetitorErrorCode.TRANSPORT_DOWN,
            CompetitorErrorCode.CHALLENGE_REQUIRED,
            CompetitorErrorCode.EMPTY_PRODUCT_SHELL,
        )

    @property
    def should_halt_batch(self) -> bool:
        """True when continuing the batch would spam a blocked or rate-limited upstream."""
        return self in (
            CompetitorErrorCode.RATE_LIMITED,
            CompetitorErrorCode.TRANSPORT_DOWN,
            CompetitorErrorCode.CHALLENGE_REQUIRED,
        )


class CompetitorFetchError(Exception):
    """Typed failure carrying marketplace, error code, and retry metadata."""

    def __init__(
        self,
        code: CompetitorErrorCode,
        message: str,
        *,
        marketplace: str,
        status_code: int | None = None,
        retry_after_s: float | None = None,
        degraded_reason: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.marketplace = marketplace
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        self.degraded_reason = degraded_reason or code.value

    @property
    def retryable(self) -> bool:
        return self.code.retryable

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": self.code.value,
            "message": str(self),
            "marketplace": self.marketplace,
            "retryable": self.retryable,
            "degraded_reason": self.degraded_reason,
        }
        if self.status_code is not None:
            payload["status_code"] = self.status_code
        if self.retry_after_s is not None:
            payload["retry_after_s"] = self.retry_after_s
        return payload


def classify_http_error(
    *,
    marketplace: str,
    status_code: int,
    body_preview: str = "",
    retry_after_s: float | None = None,
) -> CompetitorFetchError:
    """Map an HTTP status and optional body preview to a typed CompetitorFetchError."""
    lowered = body_preview.lower()
    if status_code == 429:
        return CompetitorFetchError(
            CompetitorErrorCode.RATE_LIMITED,
            f"{marketplace} rate limited (HTTP 429)",
            marketplace=marketplace,
            status_code=status_code,
            retry_after_s=retry_after_s,
        )
    if status_code == 404:
        return CompetitorFetchError(
            CompetitorErrorCode.NOT_FOUND,
            f"{marketplace} resource not found (HTTP 404)",
            marketplace=marketplace,
            status_code=status_code,
        )
    if any(
        marker in lowered
        for marker in (
            "smartcaptcha",
            "/showcaptcha",
            "checkbox_captcha",
            "cloudflare",
            "verify you are human",
            "fab_chlg",
            "antibot",
        )
    ):
        return CompetitorFetchError(
            CompetitorErrorCode.CHALLENGE_REQUIRED,
            f"{marketplace} returned anti-bot challenge (HTTP {status_code})",
            marketplace=marketplace,
            status_code=status_code,
        )
    if status_code in (307, 401, 403, 451, 498, 502, 503, 504):
        return CompetitorFetchError(
            CompetitorErrorCode.TRANSPORT_DOWN,
            f"{marketplace} refused request or is unavailable (HTTP {status_code})",
            marketplace=marketplace,
            status_code=status_code,
        )
    return CompetitorFetchError(
        CompetitorErrorCode.TRANSPORT_DOWN,
        f"{marketplace} unexpected HTTP {status_code}",
        marketplace=marketplace,
        status_code=status_code,
    )
