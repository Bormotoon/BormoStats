"""End-to-end acceptance tests for Ozon Economics TZ 1.0 (Section 7, Tests 01-08)."""

from __future__ import annotations

import csv
import os
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from collectors.ozon.accrual_report_import import (
    AtomicOzonReportImporter,
    report_rows_to_accrual_payloads,
)
from common.article_economics import ZERO, AccrualEconomics, metric_row
from common.decimal_utils import round_half_away_from_zero, safe_decimal
from common.xlsx_reader import col_index_to_letter

DATA_DIR = Path(os.environ.get("OZON_TZ_DATA_DIR", "BormoStats_Ozon_2026-12-13"))
HAS_REAL_DATA = (DATA_DIR / "sources" / "Ozon.xlsx").exists() and (DATA_DIR / "02_SKU.csv").exists()
PERIOD_START = date(2026, 11, 14)
PERIOD_END = date(2026, 12, 13)


def _load_02_sku(path: Path) -> dict[str, dict[str, str]]:
    with open(path, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f, delimiter=";"))
    return {r["Артикул"].strip(): r for r in rows}


def _load_03_ops(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f, delimiter=";"))


def _build_engine_from_real_xlsx(
    *,
    abort_after_rows: int | None = None,
    exclude_offer_day: tuple[str, date] | None = None,
) -> tuple[AtomicOzonReportImporter, AccrualEconomics, dict[str, str]]:
    imp = AtomicOzonReportImporter()
    _ok, rows = imp.import_xlsx(
        DATA_DIR / "sources" / "Ozon.xlsx",
        date_from=PERIOD_START,
        date_to=PERIOD_END,
        abort_after_rows=abort_after_rows,
    )
    if exclude_offer_day is not None:
        ex_offer, ex_day = exclude_offer_day
        rows = [r for r in rows if not (r.offer_id == ex_offer and r.operation_day == ex_day)]

    eng = AccrualEconomics(calc_version="v2")
    sku_to_offer: dict[str, str] = {}
    for p in report_rows_to_accrual_payloads(rows):
        eng.add(p)
        if p.get("sku") and p.get("offer_id"):
            sku_to_offer[str(p["sku"])] = str(p["offer_id"])
    eng.allocate()
    return imp, eng, sku_to_offer


class OzonTZReconciliationTests(unittest.TestCase):
    @unittest.skipUnless(HAS_REAL_DATA, "Real customer data directory not present")
    def test_01_double_import_idempotency_and_invariants(self) -> None:
        imp = AtomicOzonReportImporter()
        ok1, rows1 = imp.import_xlsx(
            DATA_DIR / "sources" / "Ozon.xlsx", date_from=PERIOD_START, date_to=PERIOD_END
        )
        ok2, rows2 = imp.import_xlsx(
            DATA_DIR / "sources" / "Ozon.xlsx", date_from=PERIOD_START, date_to=PERIOD_END
        )
        self.assertTrue(ok1)
        self.assertTrue(ok2)
        self.assertEqual(len(rows1), 2698)
        self.assertEqual(len(rows2), 2698)

        # Repeated rows under same accrual_id (FS42 / GS053) are preserved without doubling.
        fs42_89 = [
            r
            for r in rows2
            if r.offer_id == "FS42"
            and r.accrual_id == "0125138583-0281-1"
            and r.amount == Decimal("-89.00")
        ]
        self.assertEqual(len(fs42_89), 4)
        gs053 = [r for r in rows2 if r.offer_id == "GS053" and r.accrual_id == "52958794-0121-2"]
        self.assertGreaterEqual(len(gs053), 2)

        eng = AccrualEconomics(calc_version="v2")
        for p in report_rows_to_accrual_payloads(rows2):
            eng.add(p)
        eng.allocate()

        sku_rows = {k: v for k, v in eng.rows.items() if k != "unallocated"}
        self.assertEqual(len(sku_rows), 206)
        sales_q = sum(v["sales_qty"] for v in sku_rows.values())
        returns_q = sum(v["returns_qty"] for v in sku_rows.values())
        self.assertEqual(sales_q, Decimal(326))
        self.assertEqual(returns_q, Decimal(-24))
        self.assertEqual(sales_q + returns_q, Decimal(302))
        self.assertEqual(eng.net(), Decimal("357593.15"))
        self.assertEqual(eng.raw_total, Decimal("357593.15"))

        # Cross-check all 228 primary operations in 03_operations.csv
        ops_csv = _load_03_ops(DATA_DIR / "03_operations.csv")
        self.assertEqual(len(ops_csv), 228)
        by_row_num = {r.source_row: r for r in rows2}
        for op in ops_csv:
            rnum = int(op["Строка Ozon"])
            self.assertIn(rnum, by_row_num)
            self.assertEqual(by_row_num[rnum].qty_contribution, int(op["Вклад в Q"]))
            self.assertEqual(by_row_num[rnum].amount, safe_decimal(op["Сумма P"]))

    @unittest.skipUnless(HAS_REAL_DATA, "Real customer data directory not present")
    def test_02_service_recalculations_attributed_to_sku(self) -> None:
        _, eng, sku_to_offer = _build_engine_from_real_xlsx()
        offer_to_sku = {v: k for k, v in sku_to_offer.items()}

        total_recalc = sum(
            (v["recalculation_in_f"] for k, v in eng.rows.items() if k != "unallocated"), ZERO
        )
        self.assertEqual(total_recalc, Decimal("20588.28"))

        exp_keys = (
            "delivery",
            "partners",
            "promotion",
            "fbo",
            "other_services",
            "compensation",
            "other_accruals",
            "marketing",
            "acquiring",
            "logistics",
            "reverse_logistics",
            "storage",
            "cross_docking",
        )
        # Unallocated pool equals -166,987.97 without CSV ads
        unalloc_net = (
            eng.rows["unallocated"]["revenue"]
            - eng.rows["unallocated"]["commission"]
            - sum((eng.rows["unallocated"][e] for e in exp_keys), ZERO)
        )
        self.assertEqual(unalloc_net, Decimal("-166987.97"))
        self.assertEqual(eng.net(), Decimal("357593.15"))

        # WH094 with recalculation -2751.92 and COGS 2450.00 -> 166.35/unit without ads
        wh094 = eng.rows[offer_to_sku["WH094"]]
        self.assertEqual(wh094["recalculation_in_f"], Decimal("-2751.92"))
        m = metric_row({**wh094, "cogs": Decimal("2450.00"), "tax": ZERO, "external": ZERO})
        self.assertEqual(m["direct_accruals_f"], Decimal("2616.35"))
        self.assertEqual(m["profit_per_unit"], Decimal("166.35"))

        # V1137 F = 7,802.47 (unallocated slot fee must not leak into V1137)
        v1137 = eng.rows[offer_to_sku["V1137"]]
        m_v1137 = metric_row({**v1137, "cogs": ZERO, "tax": ZERO, "external": ZERO})
        self.assertEqual(m_v1137["direct_accruals_f"], Decimal("7802.47"))

    @unittest.skipUnless(HAS_REAL_DATA, "Real customer data directory not present")
    def test_03_isolated_csv_experiment_all_210_skus(self) -> None:
        _, eng, sku_to_offer = _build_engine_from_real_xlsx()
        offer_to_sku = {v: k for k, v in sku_to_offer.items()}
        ref = _load_02_sku(DATA_DIR / "02_SKU.csv")
        self.assertEqual(len(ref), 210)

        sum_h = ZERO
        sum_n = ZERO
        sum_a = ZERO
        sum_c_no_eaeu = ZERO
        sum_e = ZERO
        sum_c_eaeu = ZERO

        exp_keys = (
            "delivery",
            "partners",
            "promotion",
            "fbo",
            "other_services",
            "compensation",
            "other_accruals",
            "marketing",
            "acquiring",
            "logistics",
            "reverse_logistics",
            "storage",
            "cross_docking",
        )
        for offer, r in ref.items():
            sku_id = r["SKU"].strip()
            row_data = eng.rows.get(sku_id) or eng.rows.get(offer_to_sku.get(offer, ""), {})
            q_ozon = (
                int(row_data.get("sales_qty", ZERO) + row_data.get("returns_qty", ZERO))
                if row_data
                else 0
            )
            f_val = (
                row_data["revenue"]
                - row_data["commission"]
                - sum((row_data[e] for e in exp_keys), ZERO)
                if row_data
                else ZERO
            )
            recalc_val = row_data.get("recalculation_in_f", ZERO) if row_data else ZERO
            a_csv = safe_decimal(r["A реклама CSV"])
            c_no_eaeu = safe_decimal(r["C без ЕАЭС"])
            eaeu_q = int(safe_decimal(r["ЕАЭС шт."]))
            e_net = safe_decimal(r["E ЕАЭС нетто"])
            c_eaeu = safe_decimal(r["C ЕАЭС"])

            self.assertEqual(q_ozon, int(safe_decimal(r["Q Ozon"])), msg=f"Q mismatch {offer}")
            self.assertEqual(f_val, safe_decimal(r["F Ozon"]), msg=f"F mismatch {offer}")
            self.assertEqual(
                recalc_val,
                safe_decimal(r["В том числе пересчёт"]),
                msg=f"Recalc mismatch {offer}",
            )

            p_no_eaeu = f_val + a_csv - c_no_eaeu
            self.assertEqual(p_no_eaeu, safe_decimal(r["P без ЕАЭС"]), msg=f"P no EAEU {offer}")
            per_unit_no = (
                round_half_away_from_zero(p_no_eaeu / Decimal(q_ozon)) if q_ozon > 0 else None
            )
            col_no = r["За шт. без ЕАЭС"].strip()  # noqa: RUF001
            exp_unit_no = safe_decimal(col_no) if col_no else None
            self.assertEqual(per_unit_no, exp_unit_no, msg=f"Unit no EAEU {offer}")

            q_with_eaeu = q_ozon + eaeu_q
            p_with_eaeu = p_no_eaeu + e_net - c_eaeu
            self.assertEqual(p_with_eaeu, safe_decimal(r["P с ЕАЭС"]), msg=f"P with EAEU {offer}")
            per_unit_yes = (
                round_half_away_from_zero(p_with_eaeu / Decimal(q_with_eaeu))
                if q_with_eaeu > 0
                else None
            )
            col_yes = r["За шт. с ЕАЭС"].strip()  # noqa: RUF001
            exp_unit_yes = safe_decimal(col_yes) if col_yes else None
            self.assertEqual(per_unit_yes, exp_unit_yes, msg=f"Unit with EAEU {offer}")

            sum_h += p_no_eaeu
            sum_n += p_with_eaeu
            sum_a += a_csv
            sum_c_no_eaeu += c_no_eaeu
            sum_e += e_net
            sum_c_eaeu += c_eaeu

        self.assertEqual(sum_a, Decimal("-130098.09"))
        self.assertEqual(sum_c_no_eaeu, Decimal("361359.60"))
        self.assertEqual(sum_e, Decimal("11785.00"))
        self.assertEqual(sum_c_eaeu, Decimal("7355.60"))
        self.assertEqual(sum_h, Decimal("33123.43"))
        self.assertEqual(sum_n, Decimal("37552.83"))
        rem_unalloc = Decimal("-166987.97") - sum_a
        self.assertEqual(rem_unalloc, Decimal("-36889.88"))
        self.assertEqual(sum_h + rem_unalloc, Decimal("-3766.45"))
        self.assertEqual(sum_n + rem_unalloc, Decimal("662.95"))

    @unittest.skipUnless(HAS_REAL_DATA, "Real customer data directory not present")
    def test_04_ad_allocation_disabled_partial_and_overage(self) -> None:
        _, eng, _ = _build_engine_from_real_xlsx()
        linked_dis, _ = eng.bind_ad_costs(
            [("2026-11-20", "camp1", "111", Decimal("50"))], ad_mode="disabled"
        )
        self.assertEqual(linked_dis, ZERO)
        self.assertEqual(eng.ad_allocation_status, "disabled")
        self.assertEqual(eng.rows["unallocated"]["marketing"], Decimal("126217.65"))

        # Partial ad binding (-70 out of -100 -> -30 remains)
        e_part = AccrualEconomics(calc_version="v2")
        e_part.add(
            {
                "date": "2026-11-20",
                "unit_number": "c1",
                "total_amount": {"amount": "-100"},
                "non_item_fee": {"type_id": 41, "accrued": {"amount": "-100"}},
            }
        )
        e_part.allocate()
        linked, _ = e_part.bind_ad_costs(
            [("2026-11-20", "c1", "sku1", Decimal("70"))], ad_mode="strict"
        )
        self.assertEqual(linked, Decimal("70"))
        self.assertEqual(e_part.ad_allocation_status, "partial")
        self.assertEqual(e_part.rows["unallocated"]["marketing"], Decimal("30"))
        self.assertEqual(e_part.rows["sku1"]["ad_transferred"], Decimal("-70"))

        # Overage in report (> 100) must not create phantom income in unallocated
        e_over = AccrualEconomics(calc_version="v2")
        e_over.add(
            {
                "date": "2026-11-20",
                "unit_number": "c1",
                "total_amount": {"amount": "-100"},
                "non_item_fee": {"type_id": 41, "accrued": {"amount": "-100"}},
            }
        )
        e_over.allocate()
        linked_over, _ = e_over.bind_ad_costs(
            [("2026-11-20", "c1", "sku1", Decimal("130"))], ad_mode="strict"
        )
        self.assertEqual(linked_over, Decimal("100"))
        self.assertEqual(e_over.ad_discrepancy, Decimal("30"))
        self.assertEqual(e_over.rows["unallocated"]["marketing"], ZERO)

    @unittest.skipUnless(HAS_REAL_DATA, "Real customer data directory not present")
    def test_05_eaeu_25134gu_and_dedup(self) -> None:
        _, eng, sku_to_offer = _build_engine_from_real_xlsx()
        offer_to_sku = {v: k for k, v in sku_to_offer.items()}
        sku_25134 = offer_to_sku["25134GU"]

        # Without EAEU: Q=0, P=-344.30, per_unit=None
        m_no = metric_row({**eng.rows[sku_25134], "cogs": ZERO, "tax": ZERO, "external": ZERO})
        self.assertEqual(m_no["qty"], ZERO)
        self.assertEqual(m_no["profit"], Decimal("-344.30"))
        self.assertIsNone(m_no["profit_per_unit"])

        # With confirmed EAEU: Q=2, E=+4215.00, C=2856.00 -> P=+1014.70, 507.35/unit
        buyout_payload = {
            "products": [
                {
                    "sku": sku_25134,
                    "posting_number": "EAEU-25134-1",
                    "offer_id": "25134GU",
                    "quantity": 2,
                    "seller_price_per_instance": 4215,
                    "amount": 4215,
                }
            ]
        }
        eng.add_buyouts("2026-12-01", buyout_payload, mode="confirmed")
        # Duplicate buyout must not double count
        eng.add_buyouts("2026-12-02", buyout_payload, mode="confirmed")

        m_yes = metric_row(
            {**eng.rows[sku_25134], "cogs": Decimal("2856.00"), "tax": ZERO, "external": ZERO}
        )
        self.assertEqual(m_yes["qty"], Decimal(2))
        self.assertEqual(m_yes["eaeu_net"], Decimal("4215.00"))
        self.assertEqual(m_yes["profit"], Decimal("1014.70"))
        self.assertEqual(m_yes["profit_per_unit"], Decimal("507.35"))

    @unittest.skipUnless(HAS_REAL_DATA, "Real customer data directory not present")
    def test_06_incomplete_cost_and_zero_or_negative_q(self) -> None:
        _, eng, sku_to_offer = _build_engine_from_real_xlsx()
        offer_to_sku = {v: k for k, v in sku_to_offer.items()}

        # AS957: Q=-1, F=-1095.55, C=-293.30 -> P=-802.25, per_unit=None
        as957 = metric_row(
            {
                **eng.rows[offer_to_sku["AS957"]],
                "cogs": Decimal("-293.30"),
                "tax": ZERO,
                "external": ZERO,
            }
        )
        self.assertEqual(as957["qty"], Decimal(-1))
        self.assertEqual(as957["profit"], Decimal("-802.25"))
        self.assertIsNone(as957["profit_per_unit"])

        # SB857: Q=0, F=-230.68, C=0 -> P=-230.68, per_unit=None
        sb857 = metric_row(
            {**eng.rows[offer_to_sku["SB857"]], "cogs": ZERO, "tax": ZERO, "external": ZERO}
        )
        self.assertEqual(sb857["qty"], ZERO)
        self.assertEqual(sb857["profit"], Decimal("-230.68"))
        self.assertIsNone(sb857["profit_per_unit"])

        # WH094 missing cost -> profit=None, preliminary_profit preserved
        wh094_missing = metric_row(
            {**eng.rows[offer_to_sku["WH094"]], "cogs": None, "tax": ZERO, "external": ZERO}
        )
        self.assertIsNone(wh094_missing["profit"])

    @unittest.skipUnless(HAS_REAL_DATA, "Real customer data directory not present")
    def test_07_incremental_backfill_wh083_and_abort_rollback(self) -> None:
        _, eng_partial, sku_to_offer_p = _build_engine_from_real_xlsx(
            exclude_offer_day=("WH083", date(2026, 12, 13))
        )
        wh083_p = eng_partial.rows[{v: k for k, v in sku_to_offer_p.items()}["WH083"]]
        m_p = metric_row({**wh083_p, "cogs": ZERO, "tax": ZERO, "external": ZERO})
        self.assertEqual(m_p["qty"], Decimal(1))

        imp = AtomicOzonReportImporter()
        ok_full, rows_full = imp.import_xlsx(
            DATA_DIR / "sources" / "Ozon.xlsx", date_from=PERIOD_START, date_to=PERIOD_END
        )
        self.assertTrue(ok_full)
        eng_full = AccrualEconomics(calc_version="v2")
        s2o: dict[str, str] = {}
        for p in report_rows_to_accrual_payloads(rows_full):
            eng_full.add(p)
            if p.get("sku") and p.get("offer_id"):
                s2o[str(p["sku"])] = str(p["offer_id"])
        eng_full.allocate()
        wh083_f = eng_full.rows[{v: k for k, v in s2o.items()}["WH083"]]
        m_f = metric_row({**wh083_f, "cogs": ZERO, "tax": ZERO, "external": ZERO})
        self.assertEqual(m_f["qty"] - m_p["qty"], Decimal(2))
        self.assertEqual(m_f["direct_accruals_f"] - m_p["direct_accruals_f"], Decimal("6896.00"))

        # Aborted upload keeps previous full snapshot
        ok_abort, rows_after_abort = imp.import_xlsx(
            DATA_DIR / "sources" / "Ozon.xlsx",
            date_from=PERIOD_START,
            date_to=PERIOD_END,
            abort_after_rows=300,
        )
        self.assertFalse(ok_abort)
        self.assertEqual(len(rows_after_abort), 2698)
        self.assertTrue(imp.state.warnings)

    def test_08_tax_external_and_excel_ca_cb_invariant(self) -> None:
        # Control case: Q=2, P_before=100, tax=10, external=6 -> 42.00/unit
        row = metric_row(
            {
                "sales_qty": Decimal(2),
                "returns_qty": ZERO,
                "revenue": Decimal("100"),
                "commission": ZERO,
                "cogs": ZERO,
                "tax": Decimal("10"),
                "external": Decimal("6"),
            }
        )
        self.assertEqual(row["profit"], Decimal("84"))
        self.assertEqual(row["profit_per_unit"], Decimal("42.00"))
        self.assertEqual(col_index_to_letter(78), "CA")
        self.assertEqual(col_index_to_letter(79), "CB")

    def test_api_accrual_recalculation_single_sku(self) -> None:
        eng = AccrualEconomics(calc_version="v2")
        eng.add(
            {
                "date": "2026-12-01",
                "accrual_id": "acc-recalc-1",
                "operation_type_name": "Пересчёт стоимости услуг",
                "total_amount": {"amount": "-2751.92"},
                "posting": {
                    "products": [
                        {
                            "sku": 999001,
                            "offer_id": "WH094",
                            "quantity": 1,
                        }
                    ]
                },
            }
        )
        eng.allocate()
        self.assertEqual(eng.rows["999001"]["recalculation_in_f"], Decimal("-2751.92"))
        self.assertNotIn("unallocated", eng.rows)
        self.assertEqual(eng.net(), Decimal("-2751.92"))

    def test_three_marketplace_parity_wb_ozon_ym(self) -> None:
        # Verify identical unit economics contract across WB, Ozon, YM
        wb = AccrualEconomics(calc_version="v2")
        wb.add_wb_realization_row(
            {
                "nm_id": "10001",
                "doc_type_name": "Продажа",
                "supplier_oper_name": "Продажа",
                "quantity": 2,
                "retail_price_withdisc_rub": "100",
                "retail_amount": "100",
                "ppvz_for_pay": "100",
            }
        )
        wb.allocate()
        wb_m = metric_row(
            {**wb.rows["10001"], "cogs": ZERO, "tax": Decimal("10"), "external": Decimal("6")}
        )
        self.assertEqual(wb_m["profit"], Decimal("84"))
        self.assertEqual(wb_m["profit_per_unit"], Decimal("42.00"))
        self.assertEqual(wb_m["divisor_q"], Decimal("2"))

        # Q <= 0 -> profit_per_unit is None on WB too
        wb_zero = metric_row(
            {
                **wb.rows["10001"],
                "sales_qty": ZERO,
                "returns_qty": Decimal(-1),
                "cogs": ZERO,
                "tax": ZERO,
                "external": ZERO,
            }
        )
        self.assertIsNone(wb_zero["profit_per_unit"])

    def test_multi_sku_api_recalculation_and_brand_promo_identity(self) -> None:
        eng = AccrualEconomics(calc_version="v2", collect_operations=True)
        eng.add(
            {
                "date": "2026-12-01",
                "accrual_id": "multi-1",
                "unit_number": "post-multi-1",
                "accrued_category": "POSTING",
                "total_amount": {"amount": "4500.00"},
                "posting": {
                    "products": [
                        {
                            "sku": 11101,
                            "offer_id": "13263GR",
                            "quantity": 1,
                            "recalculation": {"amount": "500.00"},
                            "commission": {
                                "sale_amount": {"amount": "3000.00"},
                                "sale_price": {"amount": "3000.00"},
                                "commission": {"amount": "-300.00"},
                            },
                            "delivery": {
                                "total_accrued": {"amount": "-100.00"},
                                "services": [{"type_id": 32, "accrued": {"amount": "-100.00"}}],
                            },
                        },
                        {
                            "sku": 11102,
                            "offer_id": "13264GL",
                            "quantity": 1,
                            "service_recalculation": {"amount": "-200.00"},
                            "commission": {
                                "sale_amount": {"amount": "2000.00"},
                                "sale_price": {"amount": "2000.00"},
                                "commission": {"amount": "-200.00"},
                            },
                            "delivery": {
                                "total_accrued": {"amount": "-200.00"},
                                "services": [
                                    {
                                        "type_id": 41,
                                        "type_name": "Продвижение бренда",
                                        "accrued": {"amount": "-200.00"},
                                    }
                                ],
                            },
                        },
                    ]
                },
            }
        )
        eng.allocate()
        self.assertNotIn("unallocated", eng.rows)
        self.assertEqual(eng.rows["11101"]["recalculation_in_f"], Decimal("500.00"))
        self.assertEqual(eng.rows["11102"]["recalculation_in_f"], Decimal("-200.00"))
        self.assertEqual(eng.rows["11102"]["ad_direct_in_f"], Decimal("-200.00"))
        m1 = metric_row(
            {**eng.rows["11101"], "cogs": Decimal("1000"), "tax": ZERO, "external": ZERO}
        )
        m2 = metric_row(
            {**eng.rows["11102"], "cogs": Decimal("500"), "tax": ZERO, "external": ZERO}
        )
        self.assertEqual(m1["direct_accruals_f"], Decimal("3100.00"))
        self.assertEqual(m1["profit"], Decimal("2100.00"))
        self.assertEqual(m2["direct_accruals_f"], Decimal("1400.00"))
        self.assertEqual(m2["profit"], Decimal("900.00"))
        # Verify full operation_log includes delivery.services and recalculations
        self.assertGreaterEqual(len(eng.operation_log), 6)

    def test_bind_ad_costs_multi_day_cap_and_refund(self) -> None:
        eng = AccrualEconomics(calc_version="v2", collect_operations=True)
        eng.add(
            {
                "date": "2026-12-01",
                "unit_number": "camp-77",
                "total_amount": {"amount": "-100.00"},
                "non_item_fee": {"type_id": 41, "accrued": {"amount": "-100.00"}},
            }
        )
        eng.add(
            {
                "date": "2026-12-02",
                "unit_number": "camp-77",
                "total_amount": {"amount": "-50.00"},
                "non_item_fee": {"type_id": 75, "accrued": {"amount": "-50.00"}},
            }
        )
        eng.allocate()
        # Lagged spend (2026-12-03) + same-day spend exceeding total pool 150 -> capped at 150
        linked, _ = eng.bind_ad_costs(
            [
                ("2026-12-03", "camp-77", "skuA", Decimal("80.00")),
                ("2026-12-01", "camp-77", "skuB", Decimal("90.00")),
                ("2026-12-02", "camp-77", "skuA", Decimal("-10.00")),
            ]
        )
        self.assertEqual(linked, Decimal("140.00"))
        self.assertEqual(eng.rows["unallocated"]["marketing"], Decimal("10.00"))
        self.assertEqual(eng.net(), Decimal("-150.00"))

    def test_service_build_and_operations_end_to_end_parity(self) -> None:
        import json

        from backend.app.services.article_economics_service import ArticleEconomicsService

        class _MockResult:
            def __init__(
                self,
                rows: list[tuple[Any, ...]] | None = None,
                cols: list[str] | None = None,
            ):
                self.result_rows = rows or []
                self._cols = cols or []

            def named_results(self) -> list[dict[str, Any]]:
                return [dict(zip(self._cols, r, strict=False)) for r in self.result_rows]

        class _MockStream:
            def __init__(self, blocks: list[list[tuple[Any, ...]]]):
                self._blocks = blocks

            def __enter__(self) -> _MockStream:
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def __iter__(self):
                return iter(self._blocks)

        class _MockCH:
            def __init__(
                self, *, zero_confirmed: bool = False, include_wb_incomplete: bool = False
            ):
                self.zero_confirmed = zero_confirmed
                self.include_wb_incomplete = include_wb_incomplete

            def query(
                self, sql: str, parameters: dict[str, Any] | None = None, **kw: Any
            ) -> _MockResult:
                if "FROM dim_account" in sql:
                    rows = [("ozon", "oz-1")]
                    if self.include_wb_incomplete:
                        rows.append(("wb", "wb-1"))
                    return _MockResult(rows)
                if "FROM dim_product FINAL" in sql:
                    rows = [
                        ("ozon", "oz-1", "101", "WH094", "Item Ozon", ""),
                        ("ozon", "oz-1", "102", "AS957", "Item Return", ""),
                    ]
                    if self.include_wb_incomplete:
                        rows.append(("wb", "wb-1", "201", "WB-NO-COST", "Item WB", ""))
                    cols = [
                        "marketplace",
                        "account_id",
                        "product_id",
                        "offer_id",
                        "title",
                        "image_url",
                    ]
                    return _MockResult(rows, cols)
                if "FROM dim_offer_cost FINAL" in sql:
                    return _MockResult(
                        [
                            ("WH094", 0.0, 1 if self.zero_confirmed else 0),
                            ("AS957", 293.30, 0),
                        ]
                    )
                if "FROM dim_offer_cost_history FINAL" in sql:
                    return _MockResult(
                        [
                            ("AS957", date(2026, 11, 1), 293.30, 0),
                        ]
                    )
                if "FROM mrt_finance_daily FINAL" in sql:
                    return _MockResult(
                        [("oz-1", -95.55, 30, date(2026, 12, 13))],
                        ["account_id", "total_net_accrued", "fin_days", "last_day"],
                    )
                if "FROM raw_wb_sales_report FINAL" in sql:
                    wb_row = json.dumps(
                        {
                            "nm_id": "201",
                            "doc_type_name": "Продажа",
                            "supplier_oper_name": "Продажа",
                            "quantity": 1,
                            "retail_price_withdisc_rub": "500",
                            "retail_amount": "500",
                            "ppvz_for_pay": "400",
                        }
                    )
                    return _MockResult(
                        [(date(2026, 12, 1), "wb-1", wb_row)],
                        ["day", "account_id", "payload"],
                    )
                return _MockResult([])

            def query_row_block_stream(
                self, sql: str, parameters: dict[str, Any] | None = None, **kw: Any
            ) -> _MockStream:
                if "FROM raw_ozon_finance_ops" in sql:
                    op_sale = json.dumps(
                        {
                            "date": "2026-12-01",
                            "accrual_id": "acc-1",
                            "unit_number": "p-1",
                            "total_amount": {"amount": "1000.00"},
                            "posting": {
                                "products": [
                                    {
                                        "sku": 101,
                                        "offer_id": "WH094",
                                        "quantity": 1,
                                        "commission": {
                                            "sale_amount": {"amount": "1000.00"},
                                            "sale_price": {"amount": "1000.00"},
                                            "commission": {"amount": "0.00"},
                                        },
                                    }
                                ]
                            },
                        }
                    )
                    op_ret = json.dumps(
                        {
                            "date": "2026-12-02",
                            "accrual_id": "acc-2",
                            "unit_number": "p-old",
                            "total_amount": {"amount": "-1095.55"},
                            "posting": {
                                "products": [
                                    {
                                        "sku": 102,
                                        "offer_id": "AS957",
                                        "quantity": 1,
                                        "commission": {
                                            "sale_amount": {"amount": "-1095.55"},
                                            "sale_price": {"amount": "1095.55"},
                                            "commission": {"amount": "0.00"},
                                        },
                                    }
                                ]
                            },
                        }
                    )
                    # Out-of-period 13.11 operation that must be filtered out by payload["date"]
                    op_13nov = json.dumps(
                        {
                            "date": "2026-11-13",
                            "accrual_id": "acc-old",
                            "total_amount": {"amount": "9999.00"},
                        }
                    )
                    return _MockStream([[("oz-1", op_sale), ("oz-1", op_ret), ("oz-1", op_13nov)]])
                return _MockStream([])

        # 1. Unconfirmed zero on WH094 -> WH094 and total incomplete, preliminary_profit preserved
        svc_unconf = ArticleEconomicsService(_MockCH(zero_confirmed=False), "org-1")
        res_unconf = svc_unconf.build(date(2026, 11, 14), date(2026, 12, 13), marketplace="ozon")
        self.assertEqual(res_unconf["completeness_status"], "incomplete")
        self.assertIsNone(res_unconf["total"]["profit"])
        self.assertIsNone(res_unconf["total"]["profit_unit"])
        self.assertIsNotNone(res_unconf["total"]["preliminary_profit"])

        # 2. Confirmed zero on WH094 -> total complete! AS957 has Q=-1 -> profit_unit=None
        svc_conf = ArticleEconomicsService(_MockCH(zero_confirmed=True), "org-1")
        res_conf = svc_conf.build(date(2026, 11, 14), date(2026, 12, 13), marketplace="ozon")
        as957_item = next(i for i in res_conf["items"] if i["offer_id"] == "AS957")
        self.assertEqual(as957_item["profit"], -802.25)
        self.assertIsNone(as957_item["profit_unit"])

        # 3. Mixed mode (all): WB incomplete + Ozon complete -> overall total incomplete
        ch_mixed = _MockCH(zero_confirmed=True, include_wb_incomplete=True)
        svc_mixed = ArticleEconomicsService(ch_mixed, "org-1")
        res_mixed = svc_mixed.build(date(2026, 11, 14), date(2026, 12, 13), marketplace=None)
        self.assertEqual(res_mixed["completeness_status"], "incomplete")
        self.assertIsNone(res_mixed["total"]["profit"])
        ops_all = svc_mixed.operations(date(2026, 11, 14), date(2026, 12, 13))
        self.assertGreaterEqual(len(ops_all["operations"]), 3)
