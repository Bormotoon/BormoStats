"""Unit tests for Wave 3 loan interest integration in PnlService and DailyPnlService."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from app.services.daily_pnl_service import DailyPnlService
from app.services.pnl_service import PnlService

from common.financing_math import build_repayment_schedule
from tests.fakes import FakeResult


class _LoanPnlClickHouse:
    """In-memory ClickHouse fake supporting PnlService and DailyPnlService with WB/Ozon/YM."""

    def __init__(
        self,
        *,
        loans: list[dict[str, Any]] | None = None,
        include_org_pnl_row: bool = True,
        raise_on_loans: bool = False,
    ) -> None:
        self.loans = loans or []
        self.include_org_pnl_row = include_org_pnl_row
        self.raise_on_loans = raise_on_loans
        self.accounts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **_: Any) -> FakeResult:
        params = dict(parameters or {})
        oid = str(params.get("oid", "org-a"))

        stripped_sql = sql.lstrip()
        if stripped_sql.startswith(
            "SELECT marketplace, account_id FROM dim_account"
        ) or stripped_sql.startswith("SELECT marketplace,account_id FROM dim_account"):
            mp = str(params.get("mp") or "")
            aid = str(params.get("aid") or "")
            rows = [
                {"marketplace": m, "account_id": a}
                for m, a in self.accounts
                if (not mp or m == mp) and (not aid or a == aid)
            ]
            return FakeResult(rows)

        if "FROM sys_marketplace_connection" in sql:
            return FakeResult([{"cnt": 1}])

        if "FROM dim_org_accounting_settings" in sql:
            return FakeResult([])

        if "FROM dim_financing_instrument" in sql:
            if self.raise_on_loans:
                raise AssertionError(f"Unexpected query in legacy mock DB: {sql}")
            rows = [
                r
                for r in self.loans
                if r.get("organization_id", oid) == oid
                and int(r.get("is_deleted", 0)) == 0
                and str(r.get("status", "active")) == "active"
            ]
            return FakeResult(rows)

        if "FROM mrt_pnl_monthly" in sql:
            rows = [
                {
                    "month": date(2026, 10, 1),
                    "organization_id": oid,
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "revenue_rub": 100_000.0,
                    "commission_rub": 15_000.0,
                    "logistics_rub": 5_000.0,
                    "returns_cost_rub": 0.0,
                    "storage_rub": 1_000.0,
                    "other_costs_rub": 0.0,
                    "net_accrued_rub": 79_000.0,
                    "cogs_rub": 30_000.0,
                    "gross_profit_rub": 49_000.0,
                    "ad_cost_rub": 9_000.0,
                    "additional_expenses_rub": 0.0,
                    "operating_profit_rub": 40_000.0,
                    "ebitda_rub": 40_000.0,
                    "net_profit_rub": 40_000.0,
                    "margin_pct": 49.0,
                },
                {
                    "month": date(2026, 10, 1),
                    "organization_id": oid,
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "revenue_rub": 200_000.0,
                    "commission_rub": 30_000.0,
                    "logistics_rub": 10_000.0,
                    "returns_cost_rub": 0.0,
                    "storage_rub": 2_000.0,
                    "other_costs_rub": 0.0,
                    "net_accrued_rub": 158_000.0,
                    "cogs_rub": 58_000.0,
                    "gross_profit_rub": 100_000.0,
                    "ad_cost_rub": 20_000.0,
                    "additional_expenses_rub": 0.0,
                    "operating_profit_rub": 80_000.0,
                    "ebitda_rub": 80_000.0,
                    "net_profit_rub": 80_000.0,
                    "margin_pct": 50.0,
                },
                {
                    "month": date(2026, 10, 1),
                    "organization_id": oid,
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "revenue_rub": 50_000.0,
                    "commission_rub": 5_000.0,
                    "logistics_rub": 2_000.0,
                    "returns_cost_rub": 0.0,
                    "storage_rub": 500.0,
                    "other_costs_rub": 0.0,
                    "net_accrued_rub": 42_500.0,
                    "cogs_rub": 12_500.0,
                    "gross_profit_rub": 30_000.0,
                    "ad_cost_rub": 5_000.0,
                    "additional_expenses_rub": 0.0,
                    "operating_profit_rub": 25_000.0,
                    "ebitda_rub": 25_000.0,
                    "net_profit_rub": 25_000.0,
                    "margin_pct": 60.0,
                },
            ]
            if self.include_org_pnl_row:
                rows.append(
                    {
                        "month": date(2026, 10, 1),
                        "organization_id": oid,
                        "marketplace": "",
                        "account_id": "",
                        "revenue_rub": 0.0,
                        "commission_rub": 0.0,
                        "logistics_rub": 0.0,
                        "returns_cost_rub": 0.0,
                        "storage_rub": 0.0,
                        "other_costs_rub": 0.0,
                        "net_accrued_rub": 0.0,
                        "cogs_rub": 0.0,
                        "gross_profit_rub": 0.0,
                        "ad_cost_rub": 0.0,
                        "additional_expenses_rub": 10_000.0,
                        "operating_profit_rub": -10_000.0,
                        "ebitda_rub": -10_000.0,
                        "net_profit_rub": -10_000.0,
                        "margin_pct": 0.0,
                    }
                )
            return FakeResult(rows)

        if "FROM mrt_finance_daily" in sql:
            if "AS adjustment" in sql:
                return FakeResult([])
            mp = str(params.get("mp") or "")
            rows = [
                {
                    "day": date(2026, 10, 15),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "revenue": 100_000.0,
                    "net_accrued": 70_000.0,
                    "ads": 0.0,
                    "financing": 0.0,
                },
                {
                    "day": date(2026, 10, 15),
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "revenue": 200_000.0,
                    "net_accrued": 138_000.0,
                    "ads": 20_000.0,
                    "financing": 0.0,
                },
                {
                    "day": date(2026, 10, 15),
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "revenue": 50_000.0,
                    "net_accrued": 37_500.0,
                    "ads": 0.0,
                    "financing": 0.0,
                },
            ]
            return FakeResult([r for r in rows if not mp or r["marketplace"] == mp])

        if "FROM mrt_ads_daily" in sql:
            return FakeResult([])

        if "FROM stg_sales" in sql:
            mp = str(params.get("mp") or "")
            rows = [
                {
                    "day": date(2026, 10, 15),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "qty": 10,
                    "sales_revenue": 100_000.0,
                    "returns_amount": 0.0,
                    "net_buyer_revenue": 100_000.0,
                    "missing_buyer": 0,
                    "payout_after_commission": 79_000.0,
                    "cogs": 30_000.0,
                    "missing_costs": 0,
                },
                {
                    "day": date(2026, 10, 15),
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "qty": 20,
                    "sales_revenue": 200_000.0,
                    "returns_amount": 0.0,
                    "net_buyer_revenue": 200_000.0,
                    "missing_buyer": 0,
                    "payout_after_commission": 158_000.0,
                    "cogs": 58_000.0,
                    "missing_costs": 0,
                },
                {
                    "day": date(2026, 10, 15),
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "qty": 5,
                    "sales_revenue": 50_000.0,
                    "returns_amount": 0.0,
                    "net_buyer_revenue": 50_000.0,
                    "missing_buyer": 0,
                    "payout_after_commission": 42_500.0,
                    "cogs": 12_500.0,
                    "missing_costs": 0,
                },
            ]
            return FakeResult([r for r in rows if not mp or r["marketplace"] == mp])

        if "FROM dim_additional_expense" in sql:
            if not self.include_org_pnl_row:
                return FakeResult([])
            return FakeResult(
                [
                    {
                        "month": date(2026, 10, 1),
                        "expense_date": date(2026, 10, 15),
                        "amount_rub": 10_000.0,
                    }
                ]
            )

        return FakeResult([])


@pytest.mark.parametrize("repayment_type", ["bullet_end", "annuity", "differentiated"])
@pytest.mark.parametrize("include_org_pnl_row", [True, False])
def test_loan_interest_reduces_net_profit_below_ebitda_not_principal(
    repayment_type: str,
    include_org_pnl_row: bool,
) -> None:
    loan = {
        "instrument_id": "loan-1",
        "organization_id": "org-a",
        "principal_rub": 120_000.0,
        "received_date": date(2026, 9, 15),
        "term_months": 12,
        "annual_rate_pct": 12.0,
        "repayment_type": repayment_type,
        "status": "active",
        "is_deleted": 0,
    }
    sched = build_repayment_schedule(
        Decimal("120000"),
        date(2026, 9, 15),
        12,
        Decimal("12"),
        repayment_type,  # type: ignore[arg-type]
    )
    expected_interest = float(sched[0].interest_payment_rub)
    assert expected_interest == 1200.0

    base_ch = _LoanPnlClickHouse(loans=[], include_org_pnl_row=include_org_pnl_row)
    loan_ch = _LoanPnlClickHouse(loans=[loan], include_org_pnl_row=include_org_pnl_row)

    start, stop = date(2026, 10, 1), date(2026, 10, 31)

    # 1) Monthly PnlService check
    base_pnl = PnlService(base_ch, "org-a").get_pnl(start, stop)  # type: ignore[arg-type]
    loan_pnl = PnlService(loan_ch, "org-a").get_pnl(start, stop)  # type: ignore[arg-type]

    # Marketplace rows must remain 100% untouched (wb, ozon, ym)
    for mp in ("wb", "ozon", "ym"):
        b_mp = next(r for r in base_pnl if r.marketplace == mp)
        l_mp = next(r for r in loan_pnl if r.marketplace == mp)
        assert l_mp.loan_interest_rub == 0.0
        assert l_mp == b_mp

    # Org-level row receives interest below EBITDA (principal NEVER enters P&L)
    l_org = next(r for r in loan_pnl if r.marketplace == "")
    assert l_org.loan_interest_rub == expected_interest

    if include_org_pnl_row:
        b_org = next(r for r in base_pnl if r.marketplace == "")
        assert l_org.gross_profit_rub == b_org.gross_profit_rub
        assert l_org.operating_profit_rub == b_org.operating_profit_rub
        assert l_org.ebitda_rub == b_org.ebitda_rub
        assert l_org.net_profit_rub == round((b_org.net_profit_rub or 0.0) - expected_interest, 2)
    else:
        assert l_org.gross_profit_rub == 0.0
        assert l_org.operating_profit_rub == 0.0
        assert l_org.ebitda_rub == 0.0
        assert l_org.net_profit_rub == -expected_interest

    total_base_ebitda = round(sum(r.ebitda_rub for r in base_pnl), 2)
    total_loan_ebitda = round(sum(r.ebitda_rub for r in loan_pnl), 2)
    assert total_loan_ebitda == total_base_ebitda

    total_base_net = round(sum(r.net_profit_rub or 0.0 for r in base_pnl), 2)
    total_loan_net = round(sum(r.net_profit_rub or 0.0 for r in loan_pnl), 2)
    assert total_loan_net == round(total_base_net - expected_interest, 2)

    # 2) DailyPnlService check: full month sum equals PnlService monthly loan_interest_rub
    base_daily = DailyPnlService(base_ch, "org-a").build(start, stop)["items"]
    loan_daily = DailyPnlService(loan_ch, "org-a").build(start, stop)["items"]

    assert round(sum(it["loan_interest_rub"] for it in base_daily), 2) == 0.0
    assert round(sum(it["loan_interest_rub"] for it in loan_daily), 2) == expected_interest

    for b_it, l_it in zip(base_daily, loan_daily, strict=True):
        if b_it["day"] == "2026-10-15":
            assert l_it["loan_interest_rub"] == expected_interest
            assert l_it["before_tax"] == round(b_it["before_tax"] - expected_interest, 2)
            assert l_it["profit"] == round(b_it["profit"] - expected_interest, 2)
        else:
            assert l_it["loan_interest_rub"] == 0.0
            assert l_it["before_tax"] == b_it["before_tax"]
            assert l_it["profit"] == b_it["profit"]


def test_bullet_end_final_month_excludes_principal_from_pnl() -> None:
    """In the final month of a bullet_end loan, principal (300k) must NEVER enter P&L."""
    loan = {
        "instrument_id": "loan-bullet",
        "organization_id": "org-a",
        "principal_rub": 300_000.0,
        "received_date": date(2026, 7, 15),
        "term_months": 3,
        "annual_rate_pct": 12.0,
        "repayment_type": "bullet_end",
        "status": "active",
        "is_deleted": 0,
    }
    # Installment #3 falls on 2026-10-15: principal=300,000, interest=3,000, total_dds=303,000
    sched = build_repayment_schedule(
        Decimal("300000"), date(2026, 7, 15), 3, Decimal("12"), "bullet_end"
    )
    assert sched[2].due_date == date(2026, 10, 15)
    assert sched[2].principal_payment_rub == Decimal("300000.00")
    assert sched[2].interest_payment_rub == Decimal("3000.00")

    base_ch = _LoanPnlClickHouse(loans=[])
    loan_ch = _LoanPnlClickHouse(loans=[loan])
    start, stop = date(2026, 10, 1), date(2026, 10, 31)

    base_pnl = PnlService(base_ch, "org-a").get_pnl(start, stop)  # type: ignore[arg-type]
    loan_pnl = PnlService(loan_ch, "org-a").get_pnl(start, stop)  # type: ignore[arg-type]

    b_org = next(r for r in base_pnl if r.marketplace == "")
    l_org = next(r for r in loan_pnl if r.marketplace == "")
    assert l_org.loan_interest_rub == 3000.0
    assert l_org.ebitda_rub == b_org.ebitda_rub
    assert l_org.net_profit_rub == round((b_org.net_profit_rub or 0.0) - 3000.0, 2)

    loan_daily = DailyPnlService(loan_ch, "org-a").build(start, stop)["items"]
    assert round(sum(it["loan_interest_rub"] for it in loan_daily), 2) == 3000.0
    day_15 = next(it for it in loan_daily if it["day"] == "2026-10-15")
    assert day_15["loan_interest_rub"] == 3000.0


def test_profit_before_tax_reduced_when_present_and_multiple_loans_sum() -> None:
    loans = [
        {
            "instrument_id": "l1",
            "organization_id": "org-a",
            "principal_rub": 120_000.0,
            "received_date": date(2026, 9, 10),
            "term_months": 12,
            "annual_rate_pct": 12.0,
            "repayment_type": "annuity",
            "status": "active",
            "is_deleted": 0,
        },
        {
            "instrument_id": "l2",
            "organization_id": "org-a",
            "principal_rub": 60_000.0,
            "received_date": date(2026, 9, 20),
            "term_months": 6,
            "annual_rate_pct": 24.0,
            "repayment_type": "differentiated",
            "status": "active",
            "is_deleted": 0,
        },
        # Closed / deleted loans must be ignored
        {
            "instrument_id": "l-closed",
            "organization_id": "org-a",
            "principal_rub": 500_000.0,
            "received_date": date(2026, 9, 1),
            "term_months": 12,
            "annual_rate_pct": 18.0,
            "repayment_type": "bullet_end",
            "status": "closed",
            "is_deleted": 0,
        },
    ]
    ch = _LoanPnlClickHouse(loans=loans)
    svc = PnlService(ch, "org-a")  # type: ignore[arg-type]
    rows = svc.get_pnl(date(2026, 10, 1), date(2026, 10, 31))
    # l1 interest Oct = 1200.00; l2 interest Oct = 60,000 * 0.24 / 12 = 1200.00; total = 2400.00
    org_row = next(r for r in rows if r.marketplace == "")
    assert org_row.loan_interest_rub == 2400.0
    assert org_row.ebitda_rub == -10_000.0
    assert org_row.net_profit_rub == -12_400.0

    # Verify _apply_loan_interest also reduces profit_before_tax_rub when pre-populated
    org_row.profit_before_tax_rub = 50_000.0
    svc._apply_loan_interest(
        [org_row],
        date_from=date(2026, 10, 1),
        date_to=date(2026, 10, 31),
    )
    assert org_row.loan_interest_rub == 4800.0
    assert org_row.profit_before_tax_rub == 47_600.0
    assert org_row.ebitda_rub == -10_000.0


def test_marketplace_filter_fulfillment_filter_and_legacy_strict_db() -> None:
    loan = {
        "instrument_id": "loan-1",
        "organization_id": "org-a",
        "principal_rub": 120_000.0,
        "received_date": date(2026, 9, 15),
        "term_months": 12,
        "annual_rate_pct": 12.0,
        "repayment_type": "annuity",
        "status": "active",
        "is_deleted": 0,
    }
    base_ch = _LoanPnlClickHouse(loans=[])
    loan_ch = _LoanPnlClickHouse(loans=[loan])
    strict_ch = _LoanPnlClickHouse(loans=[loan], raise_on_loans=True)
    start, stop = date(2026, 10, 1), date(2026, 10, 31)

    # Specific marketplace filters across wb, ozon, ym must skip org-level loan interest
    for mp in ("wb", "ozon", "ym"):
        b_pnl = PnlService(base_ch, "org-a").get_pnl(start, stop, marketplace=mp)  # type: ignore[arg-type]
        l_pnl = PnlService(loan_ch, "org-a").get_pnl(start, stop, marketplace=mp)  # type: ignore[arg-type]
        assert l_pnl == b_pnl

        b_daily = DailyPnlService(base_ch, "org-a").build(start, stop, marketplace=mp)["items"]
        l_daily = DailyPnlService(loan_ch, "org-a").build(start, stop, marketplace=mp)["items"]
        assert l_daily == b_daily

    # Fulfillment model filter must skip org-level loan interest
    assert (
        PnlService(loan_ch, "org-a").get_pnl(start, stop, fulfillment_model="fbo")  # type: ignore[arg-type]
        == PnlService(base_ch, "org-a").get_pnl(start, stop, fulfillment_model="fbo")  # type: ignore[arg-type]
    )
    assert (
        DailyPnlService(loan_ch, "org-a").build(start, stop, fulfillment_model="fbo")["items"]
        == DailyPnlService(base_ch, "org-a").build(start, stop, fulfillment_model="fbo")["items"]
    )

    # Legacy strict-SQL mock DB raising AssertionError preserves 100% identical numbers
    assert (
        PnlService(strict_ch, "org-a").get_pnl(start, stop)  # type: ignore[arg-type]
        == PnlService(base_ch, "org-a").get_pnl(start, stop)  # type: ignore[arg-type]
    )
    assert (
        DailyPnlService(strict_ch, "org-a").build(start, stop)["items"]
        == DailyPnlService(base_ch, "org-a").build(start, stop)["items"]
    )
