"""Unit tests for human-readable sync status/reason messages across all marketplaces."""

from __future__ import annotations

import pytest
from app.services.sync_service import SYNC_REASON_LABELS_RU, _humanize_sync_error


@pytest.mark.parametrize(
    "code",
    [
        "all_rows_unmatched_or_conflicted",
        "partial_routing_unmatched_or_conflicted",
        "routing_directory_unavailable",
        "all_rows_other_shops_with_sales",
        "empty_netting_with_sales",
        "empty_finance_with_sales",
        "empty_report_with_sales",
        "rate_limit_budget_exhausted",
        "rate_limited_420",
        "rate_limited_429",
    ],
)
def test_humanize_sync_error_translates_known_codes(code: str) -> None:
    translated = _humanize_sync_error(code)
    assert translated == SYNC_REASON_LABELS_RU[code]
    assert translated != code
    # Also works when raw message is empty and only meta.reason is set
    assert _humanize_sync_error("", reason=code) == SYNC_REASON_LABELS_RU[code]


def test_humanize_sync_error_preserves_existing_russian_messages() -> None:
    msg = "Яндекс Маркет /v2/reports/united-netting/generate: превышен лимит запросов (HTTP 420)"
    assert _humanize_sync_error(msg, reason="rate_limited_420") == msg
    assert _humanize_sync_error("") == ""
