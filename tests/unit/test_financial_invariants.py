"""Golden Ledger financial invariant tests across wb, ozon, ym, and all (IMP-01)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from common.cogs_resolver import (
    BatchLot,
    InventoryEvent,
    resolve_cogs_for_sku,
    resolve_cogs_multi_sku,
)
from common.finance import allocate_amount


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
@pytest.mark.parametrize("method", ["fifo", "weighted_avg"])
def test_cogs_conservation_law_across_sale_return_and_sellout(
    marketplace: str,
    method: str,
) -> None:
    """Initial inventory value == total COGS after full sell-out (tolerance 0.01 RUB)."""
    lots = [
        BatchLot(
            batch_id=f"{marketplace}-b1",
            batch_date=date(2026, 10, 1),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            offer_id="SKU-GL-1",
            stage="own_warehouse",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("10"),
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        BatchLot(
            batch_id=f"{marketplace}-b2",
            batch_date=date(2026, 10, 5),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            offer_id="SKU-GL-1",
            stage="mp_warehouse",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("10"),
            unit_landed_cost_rub=Decimal("200.00"),
        ),
        # in_transit lot MUST be ignored (FIN-04)
        BatchLot(
            batch_id=f"{marketplace}-transit",
            batch_date=date(2026, 10, 1),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            offer_id="SKU-GL-1",
            stage="in_transit",
            qty_initial=Decimal("100"),
            qty_remaining=Decimal("100"),
            unit_landed_cost_rub=Decimal("999.00"),
        ),
    ]
    initial_value = Decimal("10") * Decimal("100.00") + Decimal("10") * Decimal("200.00")

    events = [
        InventoryEvent(
            event_date=date(2026, 10, 6),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            product_id="1",
            offer_id="SKU-GL-1",
            qty=Decimal("6"),
            order_id="ord-1",
        ),
        InventoryEvent(
            event_date=date(2026, 10, 8),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            product_id="1",
            offer_id="SKU-GL-1",
            qty=Decimal("2"),
            is_return=True,
            order_id="ord-1",
        ),
        # Sell remaining 16 units (total net = 20 = full sell-out of eligible lots)
        InventoryEvent(
            event_date=date(2026, 11, 2),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            product_id="1",
            offer_id="SKU-GL-1",
            qty=Decimal("16"),
            order_id="ord-2",
        ),
    ]
    res = resolve_cogs_for_sku(
        events,
        lots,
        method=method,  # type: ignore[arg-type]
        flat_unit_cost=Decimal("500.00"),
    )
    assert res.total_cogs_rub is not None
    assert not res.fallback_used
    assert abs(res.total_cogs_rub - initial_value) <= Decimal("0.01")


def test_cogs_multi_account_isolation_on_unlinked_returns() -> None:
    """Two accounts of the same marketplace sharing an offer_id never cross-contaminate (FIN-03)."""
    lots = [
        BatchLot(
            batch_id="a1-lot",
            batch_date=date(2026, 10, 1),
            marketplace="wb",
            account_id="acc-1",
            offer_id="SHARED-SKU",
            stage="mp_warehouse",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("10"),
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        BatchLot(
            batch_id="a2-lot",
            batch_date=date(2026, 10, 1),
            marketplace="wb",
            account_id="acc-2",
            offer_id="SHARED-SKU",
            stage="mp_warehouse",
            qty_initial=Decimal("10"),
            qty_remaining=Decimal("10"),
            unit_landed_cost_rub=Decimal("500.00"),
        ),
    ]
    events = [
        (
            "acc-1",
            InventoryEvent(
                event_date=date(2026, 10, 2),
                marketplace="wb",
                account_id="acc-1",
                product_id="1",
                offer_id="SHARED-SKU",
                qty=Decimal("5"),
            ),
        ),
        (
            "acc-2",
            InventoryEvent(
                event_date=date(2026, 10, 3),
                marketplace="wb",
                account_id="acc-2",
                product_id="2",
                offer_id="SHARED-SKU",
                qty=Decimal("5"),
            ),
        ),
        (
            "acc-1",
            InventoryEvent(
                event_date=date(2026, 10, 4),
                marketplace="wb",
                account_id="acc-1",
                product_id="1",
                offer_id="SHARED-SKU",
                qty=Decimal("2"),
                is_return=True,
            ),
        ),
    ]
    res = resolve_cogs_multi_sku(
        events,
        lots,
        method="fifo",
        flat_unit_costs={"acc-1": Decimal("100.00"), "acc-2": Decimal("500.00")},
    )
    assert res["acc-1"].total_cogs_rub == Decimal("300.00")
    assert res["acc-2"].total_cogs_rub == Decimal("2500.00")


def test_allocate_amount_conserves_exact_total_with_mixed_weights() -> None:
    """allocate_amount preserves penny-exact sum even with negative or zero weights (FIN-11)."""
    out = allocate_amount(
        Decimal("100.00"),
        [Decimal("-10"), Decimal("1"), Decimal("1"), Decimal("0")],
    )
    assert sum(out, Decimal("0")) == Decimal("100.00")
    assert out[0] == Decimal("0.00")
    assert out[3] == Decimal("0.00")
