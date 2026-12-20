"""Unit tests for pure-math COGS resolver (flat, FIFO, weighted_avg) across WB/Ozon/YM."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from common.cogs_resolver import (
    BatchLot,
    InventoryEvent,
    resolve_cogs_for_sku,
    resolve_cogs_multi_sku,
)


def test_flat_mode_ignores_batches_and_handles_missing_and_zero() -> None:
    lots = [
        BatchLot(
            batch_id="b1",
            batch_date=date(2026, 11, 1),
            offer_id="SKU-1",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("10"),
            unit_landed_cost_rub=Decimal("500.00"),
        )
    ]
    events = [
        InventoryEvent(
            event_date=date(2026, 11, 5),
            marketplace="wb",
            account_id="acc1",
            product_id="100",
            offer_id="SKU-1",
            qty=Decimal("3"),
        ),
        InventoryEvent(
            event_date=date(2026, 11, 6),
            marketplace="wb",
            account_id="acc1",
            product_id="100",
            offer_id="SKU-1",
            qty=Decimal("1"),
            is_return=True,
        ),
    ]
    res = resolve_cogs_for_sku(events, lots, method="flat", flat_unit_cost=Decimal("120.50"))
    assert res.method_used == "flat"
    assert res.total_cogs_rub == Decimal("241.00")
    assert res.unit_cost_rub == Decimal("120.5000")
    assert res.batch_covered_qty == Decimal("0")
    assert res.fallback_qty == Decimal("2")
    assert lots[0].qty_remaining == Decimal("10")

    missing = resolve_cogs_for_sku(events, lots, method="flat", flat_unit_cost=None)
    assert missing.total_cogs_rub is None

    zero_net = resolve_cogs_for_sku(
        [
            events[0],
            InventoryEvent(
                event_date=date(2026, 11, 7),
                marketplace="wb",
                account_id="acc1",
                product_id="100",
                offer_id="SKU-1",
                qty=Decimal("3"),
                is_return=True,
            ),
        ],
        lots,
        method="flat",
        flat_unit_cost=Decimal("120.50"),
    )
    assert zero_net.total_cogs_rub == Decimal("0.00")
    assert zero_net.unit_cost_rub is None


def test_fifo_partial_writeoffs_specificity_and_fallback() -> None:
    lots = [
        # Shared pool batch (earlier date, cost 100)
        BatchLot(
            batch_id="shared-1",
            batch_date=date(2026, 10, 1),
            marketplace="",
            account_id="",
            offer_id="ART-1",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("4"),  # 6 already written off previously
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        # Account-specific batch on same date as mp-wide batch -> specificity wins
        BatchLot(
            batch_id="ozon-acc",
            batch_date=date(2026, 10, 10),
            marketplace="ozon",
            account_id="oz-1",
            offer_id="ART-1",
            qty_initial=Decimal("5"),
            qty_remaining=Decimal("5"),
            unit_landed_cost_rub=Decimal("150.00"),
        ),
        BatchLot(
            batch_id="ozon-mp",
            batch_date=date(2026, 10, 10),
            marketplace="ozon",
            account_id="",
            offer_id="ART-1",
            qty_initial=Decimal("5"),
            qty_remaining=Decimal("5"),
            unit_landed_cost_rub=Decimal("200.00"),
        ),
        # Written-off batch must never participate
        BatchLot(
            batch_id="written-off",
            batch_date=date(2026, 9, 1),
            marketplace="",
            offer_id="ART-1",
            stage="written_off",
            qty_initial=Decimal("100"),
            qty_remaining=Decimal("100"),
            unit_landed_cost_rub=Decimal("1.00"),
        ),
        # Future batch after sale date must not participate
        BatchLot(
            batch_id="future",
            batch_date=date(2026, 12, 1),
            marketplace="",
            offer_id="ART-1",
            qty_initial=Decimal("50"),
            qty_remaining=Decimal("50"),
            unit_landed_cost_rub=Decimal("50.00"),
        ),
    ]
    events = [
        InventoryEvent(
            event_date=date(2026, 11, 1),
            marketplace="ozon",
            account_id="oz-1",
            product_id="p-1",
            offer_id="ART-1",
            qty=Decimal("16"),
            order_id="ord-1",
        )
    ]
    # Takes 4 @ 100 (400) + 5 @ 150 (750) + 5 @ 200 (1000) + 2 fallback @ 300 (600) = 2750
    res = resolve_cogs_for_sku(events, lots, method="fifo", flat_unit_cost=Decimal("300.00"))
    assert res.total_cogs_rub == Decimal("2750.00")
    assert res.batch_covered_qty == Decimal("14")
    assert res.fallback_qty == Decimal("2")
    assert res.fallback_used is True

    # Without fallback cost, uncovered shortfall returns None
    res_missing = resolve_cogs_for_sku(events, lots, method="fifo", flat_unit_cost=None)
    assert res_missing.total_cogs_rub is None


def test_fifo_linked_and_unlinked_returns() -> None:
    lots = [
        BatchLot(
            batch_id="b1",
            batch_date=date(2026, 11, 1),
            marketplace="wb",
            account_id="wb-1",
            offer_id="WB-1",
            qty_initial=Decimal("5"),
            qty_remaining=Decimal("5"),
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        BatchLot(
            batch_id="b2",
            batch_date=date(2026, 11, 5),
            marketplace="wb",
            account_id="wb-1",
            offer_id="WB-1",
            qty_initial=Decimal("5"),
            qty_remaining=Decimal("5"),
            unit_landed_cost_rub=Decimal("200.00"),
        ),
    ]
    events = [
        # ord-1 consumes 5@100 + 2@200 = 900
        InventoryEvent(
            event_date=date(2026, 11, 6),
            marketplace="wb",
            account_id="wb-1",
            product_id="1001",
            offer_id="WB-1",
            qty=Decimal("7"),
            order_id="ord-1",
        ),
        # linked return of 3 units from ord-1: LIFO restores 2@200 + 1@100 = 500 -> net 400
        InventoryEvent(
            event_date=date(2026, 11, 8),
            marketplace="wb",
            account_id="wb-1",
            product_id="1001",
            offer_id="WB-1",
            qty=Decimal("-3"),
            is_return=False,
            order_id="ord-1",
        ),
        # unlinked return of 2 units: restores most recent consumed lot + overflow
        InventoryEvent(
            event_date=date(2026, 11, 9),
            marketplace="wb",
            account_id="wb-1",
            product_id="1001",
            offer_id="WB-1",
            qty=Decimal("2"),
            is_return=True,
            order_id="unknown-order",
        ),
    ]
    # After ord-1 (900) - linked return (500) = 400 (b1 rem=1/5, b2 rem=5/5).
    # Unlinked return of 2: b1 has 4 room (consumed in this run), restores 2@100 -> 200.
    res = resolve_cogs_for_sku(events, lots, method="fifo", flat_unit_cost=Decimal("150.00"))
    assert res.total_cogs_rub == Decimal("200.00")
    assert res.batch_covered_qty == Decimal("2")


def test_weighted_avg_with_returns_and_fallback() -> None:
    lots = [
        BatchLot(
            batch_id="b1",
            batch_date=date(2026, 11, 1),
            marketplace="ym",
            account_id="ym-1",
            offer_id="YM-1",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("10"),
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        BatchLot(
            batch_id="b2",
            batch_date=date(2026, 11, 2),
            marketplace="ym",
            account_id="ym-1",
            offer_id="YM-1",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("10"),
            unit_landed_cost_rub=Decimal("200.00"),
        ),
    ]
    # WA cost = (10*100 + 10*200) / 20 = 150.0000
    events = [
        InventoryEvent(
            event_date=date(2026, 11, 5),
            marketplace="ym",
            account_id="ym-1",
            product_id="3001",
            offer_id="YM-1",
            qty=Decimal("6"),
            order_id="ym-ord-1",
        ),
        InventoryEvent(
            event_date=date(2026, 11, 7),
            marketplace="ym",
            account_id="ym-1",
            product_id="3001",
            offer_id="YM-1",
            qty=Decimal("2"),
            is_return=True,
            order_id="ym-ord-1",
        ),
    ]
    res = resolve_cogs_for_sku(
        events, lots, method="weighted_avg", flat_unit_cost=Decimal("180.00")
    )
    # 6 * 150 - 2 * 150 = 600.00
    assert res.total_cogs_rub == Decimal("600.00")
    assert res.unit_cost_rub == Decimal("150.0000")
    assert res.fallback_used is False


def test_multi_marketplace_shared_pool_fifo_and_weighted_avg() -> None:
    lots = [
        BatchLot(
            batch_id="pool-1",
            batch_date=date(2026, 11, 1),
            marketplace="",
            account_id="",
            offer_id="SHARED-SKU",
            qty_initial=Decimal("5"),
            qty_remaining=Decimal("5"),
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        BatchLot(
            batch_id="pool-2",
            batch_date=date(2026, 11, 2),
            marketplace="",
            account_id="",
            offer_id="SHARED-SKU",
            qty_initial=Decimal("5"),
            qty_remaining=Decimal("5"),
            unit_landed_cost_rub=Decimal("200.00"),
        ),
    ]
    events = [
        (
            "wb",
            InventoryEvent(
                event_date=date(2026, 11, 3),
                marketplace="wb",
                account_id="wb-1",
                product_id="101",
                offer_id="SHARED-SKU",
                qty=Decimal("4"),
                order_id="wb-1",
            ),
        ),
        (
            "ozon_cis",
            InventoryEvent(
                event_date=date(2026, 11, 4),
                marketplace="ozon",
                account_id="oz-1",
                product_id="201",
                offer_id="SHARED-SKU",
                qty=Decimal("3"),
                order_id="oz-cis-1",
            ),
        ),
        (
            "ym",
            InventoryEvent(
                event_date=date(2026, 11, 5),
                marketplace="ym",
                account_id="ym-1",
                product_id="301",
                offer_id="SHARED-SKU",
                qty=Decimal("5"),
                order_id="ym-1",
            ),
        ),
    ]
    flat_costs = {
        "wb": Decimal("250.00"),
        "ozon_cis": Decimal("250.00"),
        "ym": Decimal("250.00"),
    }
    fifo_res = resolve_cogs_multi_sku(events, lots, method="fifo", flat_unit_costs=flat_costs)
    assert fifo_res["wb"].total_cogs_rub == Decimal("400.00")  # 4 @ 100
    assert fifo_res["ozon_cis"].total_cogs_rub == Decimal("500.00")  # 1 @ 100 + 2 @ 200
    assert fifo_res["ym"].total_cogs_rub == Decimal("1100.00")  # 3 @ 200 + 2 fallback @ 250
    assert fifo_res["ym"].fallback_used is True

    wa_res = resolve_cogs_multi_sku(events, lots, method="weighted_avg", flat_unit_costs=flat_costs)
    # Initial WA = 150. WB 4*150=600, Ozon CIS 3*150=450, YM 3*150 + 2*250 = 950
    assert wa_res["wb"].total_cogs_rub == Decimal("600.00")
    assert wa_res["ozon_cis"].total_cogs_rub == Decimal("450.00")
    assert wa_res["ym"].total_cogs_rub == Decimal("950.00")
