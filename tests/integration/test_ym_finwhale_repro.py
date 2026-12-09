"""Integration reproduction of Finwhale YM unit-economics defects (8 SKUs)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.services.article_economics_service import ArticleEconomicsService

ROOT = Path(__file__).resolve().parents[2]


def _seed_finwhale_pre_fix_state(ch: Any) -> tuple[str, date, date]:
    acc = "finwhale-ym"
    run = str(uuid4())
    now = datetime.now(UTC)
    stale_ts = now - timedelta(days=2)
    sale_day = now.date() - timedelta(days=5)
    sale_ts = datetime(sale_day.year, sale_day.month, sale_day.day, 12, 0, 0, tzinfo=UTC)

    ch.command(
        "INSERT INTO dim_account (account_id, marketplace, title, organization_id) "
        "VALUES ({a:String}, 'ym', 'Finwhale YM', 'default')",
        parameters={"a": acc},
    )

    skus = [
        # (offer_id, product_id, qty, seller_price, buyer_price, cogs)
        ("13003HR", 1001, 4, 3508.0, 1926.0, 1204.0),
        ("13145GR", 1002, 2, 5850.0, 3410.0, 2010.0),
        ("13146GL", 1003, 2, 5850.0, 3410.0, 2010.0),
        ("WP723", 1004, 3, 3744.0, 2190.0, 1348.0),
        ("13203GU", 1005, 2, 5296.0, 3100.0, 1915.0),
        ("IC019", 1006, 4, 2213.0, 1350.0, 739.0),
        ("25112GU", 1007, 2, 4392.0, 2600.0, 1597.0),
        ("13175GR", 1008, 1, 8702.0, 5120.0, 3177.0),
    ]

    for offer_id, pid, _qty, seller_price, buyer_price, cogs in skus:
        ch.command(
            "INSERT INTO dim_product "
            "(marketplace, account_id, product_id, offer_id, title, updated_at) "
            "VALUES ('ym', {a:String}, {p:String}, {o:String}, {t:String}, {ts:DateTime})",
            parameters={"a": acc, "p": str(pid), "o": offer_id, "t": offer_id, "ts": stale_ts},
        )
        ch.command(
            "INSERT INTO raw_ym_offer_mappings "
            "(run_id, account_id, offer_id, market_sku, name, pictures, purchase_price, payload,"
            "ingested_at) "
            "VALUES ({r:UUID}, {a:String}, {o:String}, {p:UInt64}, {o:String}, [],"
            "{c:Float64}, '{}', {ts:DateTime})",
            parameters={"r": run, "a": acc, "o": offer_id, "p": pid, "c": cogs, "ts": stale_ts},
        )
        ch.command(
            "INSERT INTO dim_offer_cost (organization_id, offer_id, cost_price_rub, updated_at) "
            "VALUES ('default', {o:String}, {c:Float64}, {ts:DateTime})",
            parameters={"o": offer_id, "c": cogs, "ts": stale_ts},
        )
        # Old raw_ym_prices had 0.45% (AGENCY_COMMISSION) for 13203GU, IC019, 25112GU
        bad_comm = 0.45 if offer_id in {"13203GU", "IC019", "25112GU"} else 0.0
        ch.command(
            "INSERT INTO raw_ym_prices "
            "(run_id, account_id, offer_id, product_id, list_price, seller_price, cofinance_price, "
            "buyer_price, purchase_price, commission_pct, logistics_rub, acquiring_rub,"
            "snapshot_ts, payload) "
            "VALUES ({r:UUID}, {a:String}, {o:String}, {p:UInt64}, {sp:Float64}, {sp:Float64},"
            "NULL, "
            "{bp:Float64}, {c:Float64}, {cp:Float64}, 0, 0, {ts:DateTime}, '{}')",
            parameters={
                "r": run,
                "a": acc,
                "o": offer_id,
                "p": pid,
                "sp": seller_price,
                "bp": buyer_price,
                "c": cogs,
                "cp": bad_comm,
                "ts": stale_ts,
            },
        )

    # Tariff quotes for 13203GU, IC019, 25112GU (older than 1 day, fee ~17.3%)
    for offer_id, price, fee_rub, acq_rub, log_rub in [
        ("13203GU", 5296.0, 916.21, 23.83, 327.0),
        ("IC019", 2213.0, 382.85, 9.96, 137.0),
        ("25112GU", 4392.0, 759.82, 19.76, 271.0),
    ]:
        ch.command(
            "INSERT INTO raw_ym_tariff_quotes "
            "(run_id, account_id, offer_id, price, fee, acquiring, logistics, payload,"
            "snapshot_ts) "
            "VALUES ({r:UUID}, {a:String}, {o:String}, {pr:Float64}, {f:Float64},"
            "{aq:Float64}, {lg:Float64}, '{}', {ts:DateTime})",
            parameters={
                "r": run,
                "a": acc,
                "o": offer_id,
                "pr": price,
                "f": fee_rub,
                "aq": acq_rub,
                "lg": log_rub,
                "ts": stale_ts,
            },
        )

    # Order 9001: 13003HR (qty=4), normal order_stats
    def _item_payload(
        offer_id: str, pid: int, qty: int, buyer_p: float, seller_p: float
    ) -> dict[str, Any]:
        return {
            "shopSku": offer_id,
            "marketSku": pid,
            "count": qty,
            "prices": [
                {"type": "BUYER", "costPerItem": buyer_p, "total": buyer_p * qty},
                {
                    "type": "MARKETPLACE",
                    "costPerItem": seller_p - buyer_p,
                    "total": (seller_p - buyer_p) * qty,
                },
            ],
        }

    # 13003HR
    p_13003 = _item_payload("13003HR", 1001, 4, 1926.0, 3508.0)
    ch.command(
        "INSERT INTO raw_ym_orders "
        "(run_id, account_id, order_id, offer_id, product_id, status, substatus, created_at,"
        "updated_at, qty, buyer_price, seller_price, subsidy, payload, ingested_at) "
        "VALUES ({r:UUID}, {a:String}, 9001, '13003HR', 1001, 'DELIVERED', '', {ts:DateTime},"
        "{ts:DateTime}, 4, 1926, 3508, 1582, '{}', {ts:DateTime})",
        parameters={"r": run, "a": acc, "ts": sale_ts},
    )
    ch.command(
        "INSERT INTO raw_ym_order_stats "
        "(run_id, account_id, order_id, offer_id, product_id, status, created_at, updated_at,"
        "qty, buyer_price, cashback, marketplace_discount, cofinance_value, fee, acquiring,"
        "logistics, payload, ingested_at) "
        "VALUES ({r:UUID}, {a:String}, 9001, '13003HR', 1001, 'DELIVERED', {ts:DateTime},"
        "{ts:DateTime}, 4, 1926, 0, 1582, NULL, 2428.0, 320.0, 612.0, {pl:String}, {ts:DateTime})",
        parameters={"r": run, "a": acc, "ts": sale_ts, "pl": json.dumps({"item": p_13003})},
    )

    # Order 9002: multi-item order (13145GR qty=2 + 13146GL qty=2), old parser left fee/acq/log =
    # NULL
    multi_comms = [
        {"type": "FEE", "actual": 4048.20},
        {"type": "AGENCY", "actual": 351.00},
        {"type": "DELIVERY_TO_CUSTOMER", "actual": 1000.00},
    ]
    for oid_str, pid in [("13145GR", 1002), ("13146GL", 1003)]:
        item_obj = _item_payload(oid_str, pid, 2, 3410.0, 5850.0)
        ch.command(
            "INSERT INTO raw_ym_orders "
            "(run_id, account_id, order_id, offer_id, product_id, status, substatus, created_at,"
            "updated_at, qty, buyer_price, seller_price, subsidy, payload, ingested_at) "
            "VALUES ({r:UUID}, {a:String}, 9002, {o:String}, {p:UInt64}, 'DELIVERED', '',"
            "{ts:DateTime}, {ts:DateTime}, 2, 3410, 5850, 2440, '{}', {ts:DateTime})",
            parameters={"r": run, "a": acc, "o": oid_str, "p": pid, "ts": sale_ts},
        )
        ch.command(
            "INSERT INTO raw_ym_order_stats "
            "(run_id, account_id, order_id, offer_id, product_id, status, created_at,"
            "updated_at, qty, buyer_price, cashback, marketplace_discount, cofinance_value, fee,"
            "acquiring, logistics, payload, ingested_at) "
            "VALUES ({r:UUID}, {a:String}, 9002, {o:String}, {p:UInt64}, 'DELIVERED',"
            "{ts:DateTime}, {ts:DateTime}, 2, 3410, 0, 2440, NULL, NULL, NULL, NULL,"
            "{pl:String}, {ts:DateTime})",
            parameters={
                "r": run,
                "a": acc,
                "o": oid_str,
                "p": pid,
                "ts": sale_ts,
                "pl": json.dumps(
                    {"order": {"id": 9002, "commissions": multi_comms}, "item": item_obj}
                ),
            },
        )

    # Order 9003: WP723 delivered (qty=3) + cancelled orders 9004, 9005 with fee=0.0
    p_wp = _item_payload("WP723", 1004, 3, 2190.0, 3744.0)
    ch.command(
        "INSERT INTO raw_ym_orders "
        "(run_id, account_id, order_id, offer_id, product_id, status, substatus, created_at,"
        "updated_at, qty, buyer_price, seller_price, subsidy, payload, ingested_at) "
        "VALUES ({r:UUID}, {a:String}, 9003, 'WP723', 1004, 'DELIVERED', '', {ts:DateTime},"
        "{ts:DateTime}, 3, 2190, 3744, 1554, '{}', {ts:DateTime})",
        parameters={"r": run, "a": acc, "ts": sale_ts},
    )
    ch.command(
        "INSERT INTO raw_ym_order_stats "
        "(run_id, account_id, order_id, offer_id, product_id, status, created_at, updated_at,"
        "qty, buyer_price, cashback, marketplace_discount, cofinance_value, fee, acquiring,"
        "logistics, payload, ingested_at) "
        "VALUES ({r:UUID}, {a:String}, 9003, 'WP723', 1004, 'DELIVERED', {ts:DateTime},"
        "{ts:DateTime}, 3, 2190, 0, 1554, NULL, 1943.14, 168.48, 575.52, {pl:String},"
        "{ts:DateTime})",
        parameters={"r": run, "a": acc, "ts": sale_ts, "pl": json.dumps({"item": p_wp})},
    )
    for cancel_oid in (9004, 9005):
        ch.command(
            "INSERT INTO raw_ym_orders "
            "(run_id, account_id, order_id, offer_id, product_id, status, substatus, created_at,"
            "updated_at, qty, buyer_price, seller_price, subsidy, payload, ingested_at) "
            "VALUES ({r:UUID}, {a:String}, {oid:UInt64}, 'WP723', 1004,"
            "'CANCELLED_BEFORE_PROCESSING', '', {ts:DateTime}, {ts:DateTime}, 3, 2190, 3744,"
            "1554, '{}', {ts:DateTime})",
            parameters={"r": run, "a": acc, "oid": cancel_oid, "ts": sale_ts},
        )
        ch.command(
            "INSERT INTO raw_ym_order_stats "
            "(run_id, account_id, order_id, offer_id, product_id, status, created_at,"
            "updated_at, qty, buyer_price, cashback, marketplace_discount, cofinance_value, fee,"
            "acquiring, logistics, payload, ingested_at) "
            "VALUES ({r:UUID}, {a:String}, {oid:UInt64}, 'WP723', 1004, 'DELIVERED',"
            "{ts:DateTime}, {ts:DateTime}, 3, 2190, 0, 1554, NULL, 0.0, 0.0, 0.0, '{}',"
            "{ts:DateTime})",
            parameters={"r": run, "a": acc, "oid": cancel_oid, "ts": sale_ts},
        )

    # Orders 9006, 9007, 9008 for 13203GU, IC019, 25112GU (no order_stats fee, rely on
    # tariff_quotes)
    for oid_num, offer_id, pid, qty, sp, bp in [
        (9006, "13203GU", 1005, 2, 5296.0, 3100.0),
        (9007, "IC019", 1006, 4, 2213.0, 1350.0),
        (9008, "25112GU", 1007, 2, 4392.0, 2600.0),
    ]:
        ch.command(
            "INSERT INTO raw_ym_orders "
            "(run_id, account_id, order_id, offer_id, product_id, status, substatus, created_at,"
            "updated_at, qty, buyer_price, seller_price, subsidy, payload, ingested_at) "
            "VALUES ({r:UUID}, {a:String}, {oid:UInt64}, {o:String}, {p:UInt64}, 'DELIVERED',"
            "'', {ts:DateTime}, {ts:DateTime}, {q:UInt32}, {bp:Float64}, {sp:Float64},"
            "{sub:Float64}, '{}', {ts:DateTime})",
            parameters={
                "r": run,
                "a": acc,
                "oid": oid_num,
                "o": offer_id,
                "p": pid,
                "q": qty,
                "bp": bp,
                "sp": sp,
                "sub": sp - bp,
                "ts": sale_ts,
            },
        )

    # Order 9009: 13175GR (qty=1), no tariff_quotes, order_stats has NULL fee/acq/log & empty
    # commissions
    p_13175 = _item_payload("13175GR", 1008, 1, 5120.0, 8702.0)
    ch.command(
        "INSERT INTO raw_ym_orders "
        "(run_id, account_id, order_id, offer_id, product_id, status, substatus, created_at,"
        "updated_at, qty, buyer_price, seller_price, subsidy, payload, ingested_at) "
        "VALUES ({r:UUID}, {a:String}, 9009, '13175GR', 1008, 'DELIVERED', '', {ts:DateTime},"
        "{ts:DateTime}, 1, 5120, 8702, 3582, '{}', {ts:DateTime})",
        parameters={"r": run, "a": acc, "ts": sale_ts},
    )
    ch.command(
        "INSERT INTO raw_ym_order_stats "
        "(run_id, account_id, order_id, offer_id, product_id, status, created_at, updated_at,"
        "qty, buyer_price, cashback, marketplace_discount, cofinance_value, fee, acquiring,"
        "logistics, payload, ingested_at) "
        "VALUES ({r:UUID}, {a:String}, 9009, '13175GR', 1008, 'DELIVERED', {ts:DateTime},"
        "{ts:DateTime}, 1, 5120, 0, 3582, NULL, NULL, NULL, NULL, {pl:String}, {ts:DateTime})",
        parameters={"r": run, "a": acc, "ts": sale_ts, "pl": json.dumps({"item": p_13175})},
    )

    # Populate stg_sales in the pre-0059 state: buyer_price = NULL, payout = NULL, meta_json has
    # item prices
    stg_orders = [
        (9001, "13003HR", 1001, 4, 3508.0, 1926.0),
        (9002, "13145GR", 1002, 2, 5850.0, 3410.0),
        (9002, "13146GL", 1003, 2, 5850.0, 3410.0),
        (9003, "WP723", 1004, 3, 3744.0, 2190.0),
        (9006, "13203GU", 1005, 2, 5296.0, 3100.0),
        (9007, "IC019", 1006, 4, 2213.0, 1350.0),
        (9008, "25112GU", 1007, 2, 4392.0, 2600.0),
        (9009, "13175GR", 1008, 1, 8702.0, 5120.0),
    ]
    for oid_num, offer_id, pid, qty, sp, bp in stg_orders:
        meta = json.dumps({"item": _item_payload(offer_id, pid, qty, bp, sp)})
        ch.command(
            "INSERT INTO stg_sales "
            "(event_ts, marketplace, account_id, order_id, posting_number, srid, product_id,"
            "nm_id, "
            "ozon_product_id, offer_id, qty, price_gross, buyer_price, payout, is_return,"
            "last_change_ts, meta_json, ingested_at) "
            "VALUES ({ts:DateTime}, 'ym', {a:String}, {oid:String}, NULL, NULL, {p:String},"
            "{pn:UInt64}, "
            "NULL, {o:String}, {q:Int32}, {sp:Float64}, NULL, NULL, 0, {ts:DateTime},"
            "{m:String}, {ts:DateTime})",
            parameters={
                "ts": sale_ts,
                "a": acc,
                "oid": str(oid_num),
                "p": str(pid),
                "pn": pid,
                "o": offer_id,
                "q": qty,
                "sp": sp,
                "m": meta,
            },
        )

    return acc, sale_day - timedelta(days=25), sale_day + timedelta(days=1)


def _assert_finwhale_economics(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    warnings = report.get("warnings") or []
    for bad_msg in (
        "Не удалось загрузить себестоимость",
        "Не удалось загрузить расходы на рекламу",
    ):
        assert not any(bad_msg in w for w in warnings), f"Unexpected CH warning: {warnings}"
    by_sku = {row["offer_id"]: row for row in report["items"]}
    expected_skus = {
        "13003HR",
        "13145GR",
        "13146GL",
        "WP723",
        "13203GU",
        "IC019",
        "25112GU",
        "13175GR",
    }
    assert expected_skus.issubset(by_sku.keys())

    # 1. No dashes in buyer_revenue_unit for any of the 8 SKUs
    expected_buyers = {
        "13003HR": 1926.0,
        "13145GR": 3410.0,
        "13146GL": 3410.0,
        "WP723": 2190.0,
        "13203GU": 3100.0,
        "IC019": 1350.0,
        "25112GU": 2600.0,
        "13175GR": 5120.0,
    }
    for sku, exp_bp in expected_buyers.items():
        assert by_sku[sku]["buyer_revenue_unit"] is not None, f"{sku} buyer_revenue_unit is None"
        assert abs(by_sku[sku]["buyer_revenue_unit"] - exp_bp) < 0.01, f"{sku} buyer mismatch"

    # 2. Multi-SKU order 9002 (13145GR + 13146GL): exact proportional split from payload
    assert abs(by_sku["13145GR"]["commission"] - 2024.10) < 0.05
    assert abs(by_sku["13146GL"]["commission"] - 2024.10) < 0.05
    assert abs((by_sku["13145GR"]["commission"] + by_sku["13146GL"]["commission"]) - 4048.20) < 0.05
    assert abs((by_sku["13145GR"]["logistics"] + by_sku["13146GL"]["logistics"]) - 1000.00) < 0.05
    assert abs(by_sku["13145GR"]["commission_unit"] - 1012.05) < 0.05

    # 3. WP723: cancelled fee=0.0 orders must not dilute commission (~647.71/unit, NOT ~85)
    assert abs(by_sku["WP723"]["commission_unit"] - 647.71) < 1.0

    # 4. 13203GU, IC019, 25112GU: ~17.3% from tariff_quotes, NOT 0.45% (24, 10, 20)
    assert abs(by_sku["13203GU"]["commission_unit"] - 916.21) < 1.0
    assert abs(by_sku["IC019"]["commission_unit"] - 382.85) < 1.0
    assert abs(by_sku["25112GU"]["commission_unit"] - 759.82) < 1.0

    # 5. 13175GR: account-wide fallback (must be > 1000 RUB, NOT 0)
    assert by_sku["13175GR"]["commission_unit"] > 1000.0
    assert by_sku["13175GR"]["mp_cost_unit"] > 100.0

    return by_sku


def test_ym_finwhale_eight_skus_repro_before_and_after_migration(
    integration_runtime: Any,
) -> None:
    from warehouse.apply_migrations import split_sql_statements

    ch = integration_runtime.ch_client()
    try:
        acc, d_from, d_to = _seed_finwhale_pre_fix_state(ch)

        # Phase A: Before migration 0059, only mrt_price_current rebuilt (simulates immediate
        # service fallback)
        ch.command(
            (ROOT / "workers/app/sql/marts/mrt_price_current.sql").read_text(),
            parameters={"built_at": datetime.now(UTC)},
        )
        svc = ArticleEconomicsService(ch, "default")
        before_mig_report = svc.build(d_from, d_to, account_id=acc, marketplace="ym")
        _assert_finwhale_economics(before_mig_report)

        # Phase B: Run migration 0059 SQL statements automatically
        mig_sql = (
            ROOT / "warehouse/migrations/0059_rebuild_ym_marts_and_backfill_buyer_price.sql"
        ).read_text(encoding="utf-8")
        for stmt in split_sql_statements(mig_sql):
            ch.command(stmt)

        # Verify stg_sales.buyer_price was backfilled
        null_buyers = ch.query(
            "SELECT count() FROM stg_sales FINAL WHERE account_id = {a:String} AND buyer_price "
            "IS NULL",
            parameters={"a": acc},
        ).first_row[0]
        assert null_buyers == 0

        after_mig_report = svc.build(d_from, d_to, account_id=acc, marketplace="ym")
        _assert_finwhale_economics(after_mig_report)
    finally:
        ch.close()
