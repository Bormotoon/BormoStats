"""Worker suite test for fulfillment_model propagation in exports."""

from __future__ import annotations

from app.tasks.exports import build_query_parameters


def test_exports_build_query_parameters_propagates_fulfillment_model() -> None:
    for ds in ("stocks_current", "sales_daily", "pnl", "economics"):
        p = build_query_parameters(
            ds,
            "default",
            {"date_from": "2026-12-01", "date_to": "2026-12-10", "fulfillment_model": "fbs"},
        )
        assert p["fulfillment_model"] == "fbs"
