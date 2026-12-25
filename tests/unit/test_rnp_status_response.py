from datetime import date
from unittest.mock import patch

from app.services.rnp_service import RnpService


def test_ym_coverage_ignores_old_quota():
    service = RnpService.__new__(RnpService)
    service._ch = None
    service._org = "test"
    day = "2026-12-23"
    key = (day, "ym", "a")
    dataset = {
        "sales_keys": {key},
        "fin_keys": set(),
        "fin_days": {"2026-12-22"},
        "finance_acct_day": {("2026-12-22", "ym", "a"): {"fin_revenue": 1, "net_accrued": 1}},
        "sales_sku": {},
        "orders_sku": {},
        "funnel_sku": {},
        "ads_acct_day": {},
        "stocks_sku": {},
        "missing_costs_count": 0,
    }
    runs = [
        {
            "status": "success",
            "meta": {"requested_from": "2026-12-21", "requested_to": "2026-12-24"},
        },
        {
            "status": "rate_limited",
            "meta": {"reason": "quota_wait", "requested_from": day, "requested_to": day},
        },
    ]
    with (
        patch("app.services.rnp_service.TaxSettingsService") as tax,
        patch("common.task_runs.query_scoped_task_runs", return_value=runs) as query,
    ):
        tax.return_value.resolve_many.return_value = {}
        service._tax_settings = tax.return_value
        result = service._compute_coverage(
            dataset=dataset,
            accounts=[("ym", "a")],
            date_from=date(2026, 12, 22),
            date_to=date(2026, 12, 24),
        )
    assert result["finance_status"] == "complete"
    assert "лимита API" not in (result["data_status_reason"] or "")
    assert query.call_args.kwargs["allowed_accounts"] == [("ym", "a")]


def test_ym_uncovered_quota_is_reported():
    service = RnpService.__new__(RnpService)
    service._ch = None
    service._org = "test"
    dataset = {
        "sales_keys": {("2026-12-23", "ym", "a")},
        "fin_keys": set(),
        "fin_days": set(),
        "finance_acct_day": {},
        "sales_sku": {},
        "orders_sku": {},
        "funnel_sku": {},
        "ads_acct_day": {},
        "stocks_sku": {},
        "missing_costs_count": 0,
    }
    runs = [
        {
            "status": "rate_limited",
            "meta": {
                "reason": "quota_wait",
                "remaining_from": "2026-12-23",
                "remaining_to": "2026-12-23",
            },
        }
    ]
    with (
        patch("app.services.rnp_service.TaxSettingsService") as tax,
        patch("common.task_runs.query_scoped_task_runs", return_value=runs),
    ):
        tax.return_value.resolve_many.return_value = {}
        service._tax_settings = tax.return_value
        result = service._compute_coverage(
            dataset=dataset,
            accounts=[("ym", "a")],
            date_from=date(2026, 12, 23),
            date_to=date(2026, 12, 23),
        )
    assert result["finance_status"] == "rate_limited"
