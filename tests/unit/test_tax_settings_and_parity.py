"""Unit tests for unified tax settings, tax math, issue #140 fixes, and WB/Ozon/YM parity."""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from app.models.tax_settings import TaxSettingUpsert
from app.services.article_economics_service import ArticleEconomicsService
from app.services.daily_pnl_service import DailyPnlService
from app.services.pnl_service import PnlService
from app.services.tax_settings_service import TaxSettingsService
from pydantic import ValidationError

from common.pnl_tax import TaxProfile, calculate_tax


class _FakeResult:
    def __init__(self, rows: list[dict] | None = None, tuples: list[tuple] | None = None):
        self._rows = rows or []
        self._tuples = tuples

    def named_results(self):
        return iter(self._rows)

    @property
    def result_rows(self):
        if self._tuples is not None:
            return self._tuples
        return [tuple(r.values()) for r in self._rows]


# ---------------------------------------------------------------------------
# 1. Core tax math across all regimes & VAT modes
# ---------------------------------------------------------------------------


def test_calculate_tax_usn_income_plain_and_with_vat() -> None:
    plain = TaxProfile(enabled=True, regime="usn_income", tax_rate_pct=Decimal("6"))
    res = calculate_tax(plain, revenue_base=Decimal("100000"))
    assert res.tax_base_rub == Decimal("100000.00")
    assert res.income_tax_rub == Decimal("6000.00")
    assert res.vat_rub == Decimal("0.00")
    assert res.total_tax_rub == Decimal("6000.00")
    assert plain.summary_label() == "УСН «Доходы» 6%"

    with_vat_inc = TaxProfile(
        enabled=True,
        regime="usn_income",
        tax_rate_pct=Decimal("6"),
        vat_enabled=True,
        vat_rate_pct=Decimal("5"),
        vat_mode="included",
    )
    res_inc = calculate_tax(with_vat_inc, revenue_base=Decimal("105000"))
    # VAT included in 105,000 at 5% = 5,000; USN 6% on net 100,000 = 6,000
    assert res_inc.vat_rub == Decimal("5000.00")
    assert res_inc.tax_base_rub == Decimal("100000.00")
    assert res_inc.income_tax_rub == Decimal("6000.00")
    assert res_inc.total_tax_rub == Decimal("11000.00")
    assert with_vat_inc.summary_label() == "УСН «Доходы» 6% + НДС 5%"

    with_vat_top = TaxProfile(
        enabled=True,
        regime="usn_income",
        tax_rate_pct=Decimal("6"),
        vat_enabled=True,
        vat_rate_pct=Decimal("5"),
        vat_mode="on_top",
    )
    res_top = calculate_tax(with_vat_top, revenue_base=Decimal("100000"))
    assert res_top.vat_rub == Decimal("5000.00")
    assert res_top.income_tax_rub == Decimal("6000.00")
    assert res_top.total_tax_rub == Decimal("11000.00")


def test_calculate_tax_usn_income_expense_regular_and_min_tax() -> None:
    profile = TaxProfile(
        enabled=True,
        regime="usn_income_expense",
        tax_rate_pct=Decimal("15"),
        min_tax_rate_pct=Decimal("1"),
    )
    # High profit -> regular 15% applies (30,000 > 1% of 1,000,000 = 10,000)
    res_reg = calculate_tax(
        profile, revenue_base=Decimal("1000000"), profit_before_tax=Decimal("200000")
    )
    assert res_reg.min_tax_applied is False
    assert res_reg.income_tax_rub == Decimal("30000.00")
    assert res_reg.total_tax_rub == Decimal("30000.00")

    # Loss or tiny profit -> 1% minimum tax applies (10,000 > 0)
    res_min = calculate_tax(
        profile, revenue_base=Decimal("1000000"), profit_before_tax=Decimal("-50000")
    )
    assert res_min.min_tax_applied is True
    assert res_min.income_tax_rub == Decimal("10000.00")
    assert res_min.total_tax_rub == Decimal("10000.00")


def test_calculate_tax_osno_with_vat() -> None:
    profile = TaxProfile(
        enabled=True,
        regime="osno",
        tax_rate_pct=Decimal("20"),
        vat_enabled=True,
        vat_rate_pct=Decimal("20"),
        vat_mode="included",
    )
    # Revenue 120,000 -> VAT 20,000; profit before tax 50,000 -> after VAT 30,000 -> 20% = 6,000
    res = calculate_tax(
        profile, revenue_base=Decimal("120000"), profit_before_tax=Decimal("50000")
    )
    assert res.vat_rub == Decimal("20000.00")
    assert res.income_tax_rub == Decimal("6000.00")
    assert res.total_tax_rub == Decimal("26000.00")
    assert profile.summary_label() == "ОСНО 20% + НДС 20%"

    # Loss -> profit tax = 0, VAT still payable
    res_loss = calculate_tax(
        profile, revenue_base=Decimal("120000"), profit_before_tax=Decimal("10000")
    )
    assert res_loss.income_tax_rub == Decimal("0.00")
    assert res_loss.vat_rub == Decimal("20000.00")
    assert res_loss.total_tax_rub == Decimal("20000.00")


def test_tax_setting_upsert_validation() -> None:
    with pytest.raises(ValidationError):
        TaxSettingUpsert(marketplace="", account_id="acc1", tax_regime="usn_income", tax_rate_pct=6)
    with pytest.raises(ValidationError):
        TaxSettingUpsert(marketplace="ozon", account_id="default", tax_rate_pct=150)

    disabled = TaxSettingUpsert(
        marketplace="ozon",
        account_id="default",
        enabled=True,
        tax_regime="none",
        tax_rate_pct=6,
        vat_enabled=True,
        vat_rate_pct=5,
    )
    assert disabled.enabled is False
    assert disabled.tax_regime == "none"


# ---------------------------------------------------------------------------
# 2. TaxSettingsService resolution priority across WB, Ozon, YM
# ---------------------------------------------------------------------------


class _SettingsMockCh:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], dict] = {}
        self.accounts = [
            ("ozon", "oz1", "Ozon Main"),
            ("wb", "wb1", "WB Main"),
            ("ym", "ym1", "YM Main"),
        ]

    def query(self, sql: str, parameters: dict | None = None, **kwargs):
        params = parameters or {}
        if "FROM dim_tax_settings" in sql:
            oid = params.get("oid", "default")
            out = [
                r
                for (o, _mp, _aid), r in self.rows.items()
                if o == oid and int(r.get("is_deleted", 0)) == 0
            ]
            return _FakeResult(out)
        if "FROM dim_account" in sql:
            return _FakeResult(tuples=self.accounts)
        return _FakeResult([])

    def command(self, sql: str, parameters: dict | None = None) -> None:
        params = parameters or {}
        if "INSERT INTO dim_tax_settings" in sql:
            key = (params["oid"], params["mp"], params["aid"])
            self.rows[key] = {
                "marketplace": params["mp"],
                "account_id": params["aid"],
                "tax_regime": params["regime"],
                "tax_rate_pct": params["rate"],
                "vat_enabled": params["vat_enabled"],
                "vat_rate_pct": params["vat_rate"],
                "vat_mode": params["vat_mode"],
                "min_tax_rate_pct": params["min_tax_rate"],
                "enabled": params["enabled"],
                "updated_by": params["updated_by"],
                "updated_at": params["updated_at"],
                "is_deleted": params["is_deleted"],
            }


def test_tax_settings_service_priority_and_parity() -> None:
    ch = _SettingsMockCh()
    svc = TaxSettingsService(ch, "org1")

    # Org default: USN Income 6%
    svc.upsert(
        TaxSettingUpsert(marketplace="", account_id="", tax_regime="usn_income", tax_rate_pct=6),
        updated_by="admin",
    )
    # WB override: USN Income-Expense 15%
    svc.upsert(
        TaxSettingUpsert(
            marketplace="wb",
            account_id="wb1",
            tax_regime="usn_income_expense",
            tax_rate_pct=15,
            min_tax_rate_pct=1,
        ),
        updated_by="admin",
    )
    # YM override: OSNO 20% + VAT 20%
    svc.upsert(
        TaxSettingUpsert(
            marketplace="ym",
            account_id="ym1",
            tax_regime="osno",
            tax_rate_pct=20,
            vat_enabled=True,
            vat_rate_pct=20,
            vat_mode="included",
        ),
        updated_by="admin",
    )

    p_ozon = svc.resolve_for_account("ozon", "oz1")
    p_wb = svc.resolve_for_account("wb", "wb1")
    p_ym = svc.resolve_for_account("ym", "ym1")

    assert p_ozon.source == "organization"
    assert p_ozon.regime == "usn_income"
    assert p_ozon.tax_rate_pct == Decimal("6")

    assert p_wb.source == "account"
    assert p_wb.regime == "usn_income_expense"
    assert p_wb.tax_rate_pct == Decimal("15")

    assert p_ym.source == "account"
    assert p_ym.regime == "osno"
    assert p_ym.vat_enabled is True
    assert p_ym.vat_rate_pct == Decimal("20")

    # Reset WB override -> falls back to organization default
    svc.reset_account("wb", "wb1", updated_by="admin")
    p_wb_after = svc.resolve_for_account("wb", "wb1")
    assert p_wb_after.source == "organization"
    assert p_wb_after.regime == "usn_income"


# ---------------------------------------------------------------------------
# 3. Issue #140 regressions: PnlService, DailyPnlService, ArticleEconomicsService
# ---------------------------------------------------------------------------


class _PnlParityDb:
    def __init__(
        self,
        *,
        incomplete_ozon: bool = False,
        fail_ozon_realization: bool = False,
        tax_rows: list[dict] | None = None,
    ) -> None:
        self.incomplete_ozon = incomplete_ozon
        self.fail_ozon_realization = fail_ozon_realization
        self.tax_rows = tax_rows or []

    def query(self, sql: str, parameters: dict | None = None, **kwargs):
        if "FROM dim_tax_settings" in sql:
            return _FakeResult(self.tax_rows)
        if "FROM mrt_pnl_monthly" in sql:
            base_zero = dict.fromkeys(
                [
                    "commission_rub",
                    "logistics_rub",
                    "returns_cost_rub",
                    "storage_rub",
                    "other_costs_rub",
                    "gross_profit_rub",
                    "ad_cost_rub",
                    "additional_expenses_rub",
                    "operating_profit_rub",
                    "ebitda_rub",
                    "margin_pct",
                ],
                0.0,
            )
            return _FakeResult(
                [
                    {
                        **base_zero,
                        "month": date(2026, 9, 1),
                        "organization_id": "default",
                        "marketplace": "ozon",
                        "account_id": "default",
                        "revenue_rub": 0.0 if self.incomplete_ozon else 200000.0,
                        "net_accrued_rub": 0.0 if self.incomplete_ozon else 150000.0,
                        "cogs_rub": 50000.0,
                        "net_profit_rub": -50000.0 if self.incomplete_ozon else 100000.0,
                    },
                    {
                        **base_zero,
                        "month": date(2026, 9, 1),
                        "organization_id": "default",
                        "marketplace": "wb",
                        "account_id": "wb1",
                        "revenue_rub": 300000.0,
                        "net_accrued_rub": 220000.0,
                        "cogs_rub": 120000.0,
                        "net_profit_rub": 100000.0,
                    },
                    {
                        **base_zero,
                        "month": date(2026, 9, 1),
                        "organization_id": "default",
                        "marketplace": "ym",
                        "account_id": "ym1",
                        "revenue_rub": 120000.0,
                        "net_accrued_rub": 90000.0,
                        "cogs_rub": 40000.0,
                        "net_profit_rub": 50000.0,
                    },
                ]
            )
        if "FROM raw_ozon_realization_reports" in sql:
            if self.fail_ozon_realization:
                raise RuntimeError("Table raw_ozon_realization_reports unavailable")
            return _FakeResult(
                [
                    {
                        "month": date(2026, 9, 1),
                        "tax_base": Decimal("210000.00"),
                        "fetched_at": datetime(2026, 10, 5),
                    }
                ]
            )
        if "FROM raw_ozon_finance_balance" in sql:
            return _FakeResult([{"month": date(2026, 9, 1), "days": 30}])
        if "FROM raw_ozon_finance_ops" in sql:
            return _FakeResult([])
        if "FROM raw_ozon_cis_buyouts" in sql:
            return _FakeResult([])
        if "FROM raw_wb_sales_report" in sql:
            return _FakeResult(
                [
                    {
                        "account_id": "wb1",
                        "month": date(2026, 9, 1),
                        "rows_cnt": 10,
                        "retail_base": Decimal("300000.00"),
                        "fetched_at": datetime(2026, 10, 5),
                    }
                ]
            )
        if "FROM mrt_finance_daily" in sql:
            if "marketplace = 'ym'" in sql:
                return _FakeResult(
                    [
                        {
                            "account_id": "ym1",
                            "month": date(2026, 9, 1),
                            "revenue_base": Decimal("120000.00"),
                            "tx_cnt": 12,
                        }
                    ]
                )
            return _FakeResult([])
        if "FROM stg_sales" in sql:
            return _FakeResult([])
        if "FROM sys_task_runs" in sql:
            return _FakeResult([])
        return _FakeResult([])


def test_pnl_handles_incomplete_finance_none_profit_without_crashing() -> None:
    """Issue #140 root cause: net_profit_rub=None must not crash Decimal(str(None))."""
    db = _PnlParityDb(
        incomplete_ozon=True,
        tax_rows=[
            {
                "marketplace": "ozon",
                "account_id": "default",
                "tax_regime": "usn_income",
                "tax_rate_pct": 8.0,
                "vat_enabled": 0,
                "vat_rate_pct": 0.0,
                "vat_mode": "included",
                "min_tax_rate_pct": 1.0,
                "enabled": 1,
                "is_deleted": 0,
            }
        ],
    )
    rows = PnlService(db, "default").get_pnl()
    ozon_row = next(r for r in rows if r.marketplace == "ozon")
    assert ozon_row.finance_status == "missing"
    assert ozon_row.profit_before_tax_rub is None
    assert ozon_row.net_profit_rub is None
    assert ozon_row.tax_enabled is True
    assert ozon_row.tax_status == "estimated"


def test_pnl_mixed_mode_parity_different_regimes_for_ozon_wb_ym() -> None:
    db = _PnlParityDb(
        tax_rows=[
            {
                "marketplace": "ozon",
                "account_id": "default",
                "tax_regime": "usn_income",
                "tax_rate_pct": 6.0,
                "vat_enabled": 1,
                "vat_rate_pct": 5.0,
                "vat_mode": "included",
                "min_tax_rate_pct": 1.0,
                "enabled": 1,
                "is_deleted": 0,
            },
            {
                "marketplace": "wb",
                "account_id": "wb1",
                "tax_regime": "usn_income_expense",
                "tax_rate_pct": 15.0,
                "vat_enabled": 0,
                "vat_rate_pct": 0.0,
                "vat_mode": "included",
                "min_tax_rate_pct": 1.0,
                "enabled": 1,
                "is_deleted": 0,
            },
            {
                "marketplace": "ym",
                "account_id": "ym1",
                "tax_regime": "osno",
                "tax_rate_pct": 20.0,
                "vat_enabled": 1,
                "vat_rate_pct": 20.0,
                "vat_mode": "included",
                "min_tax_rate_pct": 1.0,
                "enabled": 1,
                "is_deleted": 0,
            },
        ]
    )
    rows = PnlService(db, "default").get_pnl()
    by_mp = {r.marketplace: r for r in rows}

    # Ozon: 210,000 -> VAT 5% included = 10,000; USN 6% on 200,000 = 12,000; total = 22,000
    assert by_mp["ozon"].tax_status == "confirmed"
    assert by_mp["ozon"].vat_rub == pytest.approx(10000.0)
    assert by_mp["ozon"].income_tax_rub == pytest.approx(12000.0)
    assert by_mp["ozon"].tax_rub == pytest.approx(22000.0)
    assert by_mp["ozon"].net_profit_rub == pytest.approx(78000.0)

    # WB: profit 100,000 -> 15% = 15,000 (> min tax 1% of 300,000 = 3,000)
    assert by_mp["wb"].tax_status == "confirmed"
    assert by_mp["wb"].tax_rub == pytest.approx(15000.0)
    assert by_mp["wb"].net_profit_rub == pytest.approx(85000.0)

    # YM: rev 120k -> VAT 20% inc = 20k; profit 50k - 20k = 30k -> 20% = 6k; total = 26k
    assert by_mp["ym"].tax_status == "confirmed"
    assert by_mp["ym"].vat_rub == pytest.approx(20000.0)
    assert by_mp["ym"].income_tax_rub == pytest.approx(6000.0)
    assert by_mp["ym"].tax_rub == pytest.approx(26000.0)
    assert by_mp["ym"].net_profit_rub == pytest.approx(24000.0)


def test_pnl_realization_query_failure_falls_back_gracefully_with_reason() -> None:
    db = _PnlParityDb(
        fail_ozon_realization=True,
        tax_rows=[
            {
                "marketplace": "ozon",
                "account_id": "default",
                "tax_regime": "usn_income",
                "tax_rate_pct": 8.0,
                "vat_enabled": 0,
                "vat_rate_pct": 0.0,
                "vat_mode": "included",
                "min_tax_rate_pct": 1.0,
                "enabled": 1,
                "is_deleted": 0,
            }
        ],
    )
    rows = PnlService(db, "default").get_pnl()
    ozon_row = next(r for r in rows if r.marketplace == "ozon")
    assert ozon_row.tax_status == "estimated"
    assert ozon_row.tax_error_reason is not None
    assert "Ozon" in ozon_row.tax_error_reason


def test_daily_pnl_ignores_malformed_ozon_payload_without_date_key() -> None:
    """Malformed raw_ozon_finance_ops payload without 'date' must not raise KeyError."""

    class _MalformedOpsDb:
        def query(self, sql: str, parameters: dict | None = None, **kwargs):
            if "FROM dim_account" in sql:
                return _FakeResult(tuples=[("ozon", "default")])
            if "FROM raw_ozon_finance_ops" in sql:
                return _FakeResult(
                    [
                        {"payload": json.dumps({"total_amount": 100})},  # missing 'date'
                        {"payload": "not-json"},
                    ]
                )
            return _FakeResult([])

    res = DailyPnlService(_MalformedOpsDb(), "default").build(
        date(2026, 11, 1), date(2026, 11, 3), marketplace="ozon", account_id="default"
    )
    assert len(res["items"]) == 3


def test_article_economics_marks_profit_preliminary_and_surfaces_reason_on_tax_error() -> None:
    """On tax error, Economics must set tax_status='error', is_estimated=True, and reason."""

    class _MinimalEconDb:
        def query(self, sql: str, parameters: dict | None = None, **kwargs):
            if "FROM dim_account" in sql:
                return _FakeResult(tuples=[("ozon", "default")])
            return _FakeResult([])

        def query_row_block_stream(
            self, sql: str, parameters: dict | None = None, settings: dict | None = None
        ):
            class _EmptyStream:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def __iter__(self):
                    return iter([])

            return _EmptyStream()

    with (
        patch.dict(
            os.environ,
            {
                "PNL_REALIZATION_TAX_ENABLED": "true",
                "PNL_TAX_ORGANIZATION_ID": "default",
                "PNL_TAX_ACCOUNT_ID": "default",
                "PNL_TAX_RATE_PCT": "8",
            },
        ),
        patch.object(PnlService, "get_pnl", side_effect=RuntimeError("ClickHouse timeout")),
    ):
        res = ArticleEconomicsService(_MinimalEconDb(), "default").build(
            date(2026, 11, 1), date(2026, 11, 30), marketplace="ozon", account_id="default"
        )

    assert res["tax_enabled"] is True
    assert res["tax_status"] == "error"
    assert res["tax_estimate"] is True
    assert res["is_estimated"] is True
    assert res["completeness_status"] == "incomplete"
    assert res["tax_error_reason"] is not None
    assert "ClickHouse timeout" in res["tax_error_reason"]
    assert res["total"]["is_estimated"] is True
    assert res["total"]["completeness_status"] == "incomplete"
