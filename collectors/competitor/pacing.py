"""Feature flags, optional dependency checks, and polite request pacing.

Ensures public competitor parsing is strictly opt-in, never spams upstream
marketplaces, and halts immediately when a block/challenge is detected.
"""

from __future__ import annotations

import importlib.util
import os
import random
import time
from dataclasses import dataclass, field

from collectors.competitor.errors import CompetitorErrorCode, CompetitorFetchError


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        val = float(raw.strip())
    except ValueError:
        return default
    return max(minimum, val)


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, val)


def is_competitor_parsing_enabled() -> bool:
    """Return True only when user explicitly enabled public competitor parsing."""
    return _env_flag("COMPETITOR_PARSING_ENABLED", default=False)


def is_competitor_crawl_logging_enabled() -> bool:
    """Return True when detailed per-request crawl logs are enabled in settings."""
    return _env_flag("COMPETITOR_CRAWL_LOGGING_ENABLED", default=False)


def is_curl_cffi_available() -> bool:
    """Return True when optional curl_cffi TLS-impersonation package is installed."""
    return importlib.util.find_spec("curl_cffi") is not None


def get_competitor_observability_settings() -> dict[str, object]:
    """Return current competitor parsing & crawl logging settings snapshot."""
    return {
        "parsing_enabled": is_competitor_parsing_enabled(),
        "crawl_logging_enabled": is_competitor_crawl_logging_enabled(),
        "curl_cffi_available": is_curl_cffi_available(),
        "min_gap_seconds": _env_float("COMPETITOR_MIN_GAP_SECONDS", 2.0, minimum=0.0),
        "max_requests_per_run": _env_int("COMPETITOR_MAX_REQUESTS_PER_RUN", 100, minimum=1),
    }


@dataclass
class PolitePacer:
    """Per-run request pacer with min-gap, jitter, budget, and halt-on-block."""

    marketplace: str
    min_gap_seconds: float = field(
        default_factory=lambda: _env_float("COMPETITOR_MIN_GAP_SECONDS", 2.0, minimum=0.0)
    )
    jitter_seconds: float = field(
        default_factory=lambda: _env_float("COMPETITOR_JITTER_SECONDS", 0.75, minimum=0.0)
    )
    max_requests: int = field(
        default_factory=lambda: _env_int("COMPETITOR_MAX_REQUESTS_PER_RUN", 100, minimum=1)
    )
    _requests_made: int = 0
    _last_request_monotonic: float | None = None
    _halted_reason: CompetitorErrorCode | None = None

    @property
    def requests_made(self) -> int:
        return self._requests_made

    @property
    def halted(self) -> bool:
        return self._halted_reason is not None

    @property
    def halted_reason(self) -> CompetitorErrorCode | None:
        return self._halted_reason

    def before_request(self) -> None:
        """Enforce budget, halt state, and polite delay before an upstream call."""
        if self._halted_reason is not None:
            raise CompetitorFetchError(
                self._halted_reason,
                f"{self.marketplace} crawl halted after {self._halted_reason.value}",
                marketplace=self.marketplace,
                degraded_reason=f"halted:{self._halted_reason.value}",
            )
        if self._requests_made >= self.max_requests:
            self._halted_reason = CompetitorErrorCode.RATE_LIMITED
            raise CompetitorFetchError(
                CompetitorErrorCode.RATE_LIMITED,
                f"{self.marketplace} per-run request budget ({self.max_requests}) reached",
                marketplace=self.marketplace,
                degraded_reason="request_budget_exhausted",
            )

        now = time.monotonic()
        if self._last_request_monotonic is not None and self.min_gap_seconds > 0:
            elapsed = now - self._last_request_monotonic
            jitter = random.uniform(0.0, self.jitter_seconds) if self.jitter_seconds > 0 else 0.0
            sleep_for = (self.min_gap_seconds + jitter) - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)

        self._last_request_monotonic = time.monotonic()
        self._requests_made += 1

    def record_error(self, err: CompetitorFetchError) -> None:
        """Halt further requests in this run when upstream blocks or challenges us."""
        if err.code.should_halt_batch:
            self._halted_reason = err.code
