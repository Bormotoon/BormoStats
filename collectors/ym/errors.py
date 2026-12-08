"""Typed errors returned by Yandex Market Partner API operations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class YmApiError(RuntimeError):
    """Base error for Yandex Market API failures."""


class YmRateLimitError(YmApiError):
    """Yandex Market's HTTP 420 rate limit response."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: int = 75,
        endpoint: str = "",
        status_code: int = 420,
        next_retry_at: datetime | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        self.endpoint = endpoint
        self.status_code = status_code
        self.next_retry_at = next_retry_at or (
            datetime.now(UTC) + timedelta(seconds=self.retry_after_seconds)
        )


class YmAuthError(YmApiError):
    """Invalid or insufficient Yandex Market API credentials."""


class YmReportValidationError(YmApiError, ValueError):
    """Malformed or unexpected Yandex Market report structure or field type."""

    def __init__(
        self,
        message: str,
        *,
        endpoint: str = "",
        report_type: str = "",
        parameter: str = "",
        expected_type: str = "",
        actual_type: str = "",
    ) -> None:
        super().__init__(message)
        self.endpoint = endpoint
        self.report_type = report_type
        self.parameter = parameter
        self.expected_type = expected_type
        self.actual_type = actual_type
