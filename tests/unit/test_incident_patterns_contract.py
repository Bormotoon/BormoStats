"""Cross-platform contract tests for systemic patterns in INCIDENT_PATTERNS_AND_CHECKS.md."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from collectors.ozon.accrual_report_import import AtomicOzonReportImporter
from collectors.ozon.parsers import _to_day, parse_finance_accruals
from collectors.ozon.sku_ad_reports import parse_sku_report_payload, rows_to_clickhouse_tuples
from collectors.ym.parsers import (
    _parse_report_day,
    parse_united_marketplace_services,
    parse_united_netting_bonuses,
    parse_united_netting_with_stats,
)
from common.task_runs import run_matches_accounts

# ---------------------------------------------------------------------------
# Pattern 1: ID-space separation & scientific notation
# ---------------------------------------------------------------------------


def test_ym_netting_separates_partner_id_from_campaign_and_ad_campaign() -> None:
    """partnerId must NEVER be populated from campaignId or saleCampaignId."""
    rows = [
        {
            "businessId": "1001",
            "campaignId": "2002",
            "saleCampaignId": "3003",
            "orderId": "4004",
            "offerId": "2.17081369E8",
            "transactionDate": "2026-12-10",
            "transactionType": "Доставка покупателю",
            "transactionSource": "Заказ",
            "bankSum": -150.0,
        }
    ]
    parsed, _bonuses, _stats = parse_united_netting_with_stats(rows, "run-1", "acc-1")
    assert len(parsed) == 1
    assert parsed[0]["business_id"] == "1001"
    assert parsed[0]["partner_id"] == ""
    assert parsed[0]["offer_id"] == "217081369"


def test_ym_marketplace_services_normalizes_scientific_multi_shop_and_offer_id() -> None:
    sheets = {
        "Размещение товаров и услуг": [
            {
                "ID бизнес-аккаунта": "1001",
                "ID магазинов": "2.17081369E8, 2.17081370E8",
                "Номер кампании": "999888",
                "Ваш SKU": "1.23456789E8",
                "Дата оказания услуги": "2026-12-10",
                "Стоимость услуги с учётом скидки, ₽": 100.0,
            }
        ]
    }
    rows = parse_united_marketplace_services(sheets, "run-1", "acc-1", business_id="1001")
    assert len(rows) == 1
    assert rows[0]["shop_id"] == "217081369,217081370"
    assert rows[0]["ad_campaign_id"] == "999888"
    assert rows[0]["offer_id"] == "123456789"


def test_ozon_sku_ad_reports_scientific_sku_orders_money_and_aggregation() -> None:
    payload = {
        "camp-1": {
            "report": {
                "rows": [
                    {
                        "date": "10.12.2026",
                        "sku": "1.23456789E8",
                        "views": "1 000",
                        "clicks": "50",
                        "orders": "3",
                        "moneySpent": "250,50",
                        "ordersMoney": "1 500,00",
                    },
                    {
                        "date": "10.12.2026",
                        "sku": "123456789.0",
                        "views": "200",
                        "clicks": "10",
                        "orders": "1",
                        "moneySpent": "49,50",
                        "ordersMoney": "500,00",
                    },
                ]
            }
        }
    }
    parsed = parse_sku_report_payload(payload)
    assert len(parsed) == 2
    tuples = rows_to_clickhouse_tuples(parsed, run_id="run-1", account_id="oz-1")
    assert len(tuples) == 1
    # Tuple layout: run_id, account_id, day, campaign_id, sku, offer_id, title,
    # impressions, clicks, cost, orders, revenue, raw_json
    row = tuples[0]
    assert row[2] == date(2026, 12, 10)
    assert row[4] == 123456789
    assert row[7] == 1200
    assert row[8] == 60
    assert row[9] == pytest.approx(300.0)
    assert row[10] == 4
    assert row[11] == pytest.approx(2000.0)


# ---------------------------------------------------------------------------
# Pattern 2 & 6: Tenant-scoped sys_task_runs & fail-safe Ozon CIS
# ---------------------------------------------------------------------------


def test_sys_task_runs_tenant_isolation_prevents_default_collision() -> None:
    org_a_accounts = {("wb", "default")}
    # Ozon "default" must NOT match WB "default"
    assert not run_matches_accounts(
        "tasks.ozon_collect.ozon_finance_incremental",
        {"account_id": "default"},
        org_a_accounts,
    )
    # WB "default" matches WB "default"
    assert run_matches_accounts(
        "tasks.wb_collect.wb_finance_report",
        {"account_id": "default"},
        org_a_accounts,
    )
    # Unscoped empty meta must NOT leak when allow_unscoped=False
    assert not run_matches_accounts(
        "tasks.wb_collect.wb_finance_report",
        {},
        org_a_accounts,
        allow_unscoped=False,
    )


def test_ozon_cis_dedup_failure_raises_instead_of_double_counting() -> None:
    from app.services.ozon_cis_service import OzonCisDataError, cis_adjustments

    class _FailingDedupCh:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> Any:
            if "raw_ozon_cis_buyouts" in sql:

                class _Res:
                    @staticmethod
                    def named_results() -> list[dict[str, Any]]:
                        return [
                            {
                                "day": date(2026, 12, 5),
                                "posting_number": "P-1",
                                "sku": "12345",
                                "offer_id": "OFF-1",
                                "quantity": 1,
                                "seller_price": Decimal("1000"),
                                "amount": Decimal("850"),
                                "commission": Decimal("150"),
                                "payout": Decimal("850"),
                                "payload": "",
                            }
                        ]

                return _Res()
            if "raw_ozon_finance_ops" in sql:
                raise RuntimeError("clickhouse timeout")
            raise AssertionError(f"Unexpected query: {sql}")

    with pytest.raises(OzonCisDataError):
        cis_adjustments(_FailingDedupCh(), "oz-1", date(2026, 12, 1), date(2026, 12, 31))


# ---------------------------------------------------------------------------
# Pattern 4: Primary key stability (ReplacingMergeTree)
# ---------------------------------------------------------------------------


def test_ym_bonus_transaction_id_consistent_across_parsers_and_status_transition() -> None:
    pending_row = {
        "businessId": "1001",
        "partnerId": "2002",
        "orderId": "555001",
        "offerId": "SKU-1",
        "transactionDate": "2026-12-05",
        "transactionType": "Начисление баллов",
        "transactionSource": "Баллы за скидку Маркета",
        "bankSum": 120.0,
        "bonusAccountYearMonth": "",
    }
    confirmed_row = {**pending_row, "bonusAccountYearMonth": "2026-12"}

    _m1, via_stats_pending, _s1 = parse_united_netting_with_stats([pending_row], "r1", "a1")
    _m2, via_stats_confirmed, _s2 = parse_united_netting_with_stats([confirmed_row], "r2", "a1")
    via_bonuses_confirmed = parse_united_netting_bonuses([confirmed_row], "r3", "a1")

    assert via_stats_pending[0]["transaction_id"] == via_stats_confirmed[0]["transaction_id"]
    assert via_stats_confirmed[0]["transaction_id"] == via_bonuses_confirmed[0]["transaction_id"]


def test_ym_marketplace_services_pk_stable_across_row_num_and_act_closure() -> None:
    base = {
        "ID бизнес-аккаунта": "1001",
        "ID магазина": "2002",
        "Ваш SKU": "SKU-1",
        "Дата оказания услуги": "2026-12-05",
        "Стоимость услуги с учётом скидки, ₽": 50.0,
        "Строка ЯМ": "12",
        "Дата формирования акта или УПД": "",
    }
    updated = {
        **base,
        "Строка ЯМ": "47",
        "Дата формирования акта или УПД": "2026-12-31",
    }
    r1 = parse_united_marketplace_services(
        {"Размещение товаров и услуг": [base]}, "run-1", "a1", business_id="1001"
    )
    r2 = parse_united_marketplace_services(
        {"Размещение товаров и услуг": [updated]}, "run-2", "a1", business_id="1001"
    )
    assert r1[0]["service_row_id"] == r2[0]["service_row_id"]


def test_ozon_finance_accruals_rejects_empty_string_id() -> None:
    rows = parse_finance_accruals(
        [
            {"accrual_id": "", "date": "2026-12-10", "total_amount": 100},
            {"accrual_id": "   ", "date": "2026-12-10", "total_amount": 100},
            {"accrual_id": "ACC-1", "date": "2026-12-10", "total_amount": 100},
        ],
        run_id="r1",
        account_id="oz-1",
    )
    assert len(rows) == 1
    assert rows[0]["operation_id"] == "ACC-1"


def test_ozon_accrual_importer_snapshot_digest_is_order_independent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collectors.ozon import accrual_report_import as ari

    row_a = ari.OzonAccrualReportRow(
        source_row=2,
        accrual_id="P-1",
        operation_day=date(2026, 12, 10),
        service_group="sales",
        operation_type="revenue",
        offer_id="ART-1",
        sku="111",
        quantity=1,
        qty_contribution=1,
        amount=Decimal("1000"),
        order_date=date(2026, 12, 9),
        component_key="ck-1",
        occurrence_idx=0,
    )
    row_b = ari.OzonAccrualReportRow(
        source_row=3,
        accrual_id="P-2",
        operation_day=date(2026, 12, 10),
        service_group="logistics",
        operation_type="delivery",
        offer_id="ART-2",
        sku="222",
        quantity=1,
        qty_contribution=0,
        amount=Decimal("-150"),
        order_date=date(2026, 12, 9),
        component_key="ck-2",
        occurrence_idx=0,
    )
    imp1 = AtomicOzonReportImporter()
    imp2 = AtomicOzonReportImporter()
    monkeypatch.setattr(ari, "parse_ozon_accruals_xlsx", lambda *_a, **_kw: [row_a, row_b])
    ok1, _ = imp1.import_xlsx("dummy1.xlsx")
    monkeypatch.setattr(ari, "parse_ozon_accruals_xlsx", lambda *_a, **_kw: [row_b, row_a])
    ok2, _ = imp2.import_xlsx("dummy2.xlsx")
    assert ok1 and ok2
    assert imp1.state.active_version == imp2.state.active_version


# ---------------------------------------------------------------------------
# Pattern 5: Day-boundary (UTC vs Europe/Moscow) & Excel serial dates
# ---------------------------------------------------------------------------


def test_ozon_and_ym_day_parsers_convert_utc_timestamps_to_moscow_date() -> None:
    # 21:30 UTC on Nov 30 == 00:30 MSK on Dec 1
    assert _to_day("2026-11-30T21:30:00Z") == date(2026, 12, 1)
    assert _parse_report_day("2026-11-30T21:30:00Z") == date(2026, 12, 1)
    assert _parse_report_day(datetime(2026, 11, 30, 21, 30, tzinfo=None)) == date(2026, 11, 30)
    # Excel serial date: 46000 -> 2025-12-09
    assert _parse_report_day("46000") == date(2025, 12, 9)
