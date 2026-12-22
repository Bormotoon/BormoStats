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


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
@pytest.mark.parametrize("method", ["fifo", "weighted_avg"])
def test_cogs_october_invariance_to_date_from_replay(
    marketplace: str,
    method: str,
) -> None:
    """Replaying from min(batch_date) keeps October COGS invariant to date_from (FIN-04)."""
    lots = [
        BatchLot(
            batch_id=f"{marketplace}-sep",
            batch_date=date(2026, 9, 1),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            offer_id="SKU-INV",
            stage="mp_warehouse",
            qty_initial=Decimal("100"),
            qty_remaining=Decimal("100"),
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        BatchLot(
            batch_id=f"{marketplace}-oct",
            batch_date=date(2026, 10, 1),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            offer_id="SKU-INV",
            stage="mp_warehouse",
            qty_initial=Decimal("100"),
            qty_remaining=Decimal("100"),
            unit_landed_cost_rub=Decimal("200.00"),
        ),
    ]
    sep_event = (
        "sep",
        InventoryEvent(
            event_date=date(2026, 9, 15),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            product_id="10",
            offer_id="SKU-INV",
            qty=Decimal("100"),
            order_id="ord-sep",
        ),
    )
    oct_event = (
        "oct",
        InventoryEvent(
            event_date=date(2026, 10, 15),
            marketplace=marketplace,
            account_id=f"{marketplace}-1",
            product_id="10",
            offer_id="SKU-INV",
            qty=Decimal("100"),
            order_id="ord-oct",
        ),
    )
    res_full = resolve_cogs_multi_sku(
        [sep_event, oct_event],
        lots,
        method=method,  # type: ignore[arg-type]
        flat_unit_costs={"sep": Decimal("100.00"), "oct": Decimal("200.00")},
    )
    # October MUST consume the 200 RUB lot (= 20 000 RUB), not the depleted September 100 RUB lot
    assert res_full["oct"].total_cogs_rub == Decimal("20000.00")


def test_ozon_cis_uses_historical_cost_by_sale_day() -> None:
    """Changing cost from 300 to 500 on Dec 1 does not alter October CIS COGS (FIN-05)."""
    from app.services.ozon_cis_service import cis_adjustments

    class _FakeRes:
        def __init__(self, rows: list[dict[str, object]]) -> None:
            self._rows = rows
            self.result_rows = [tuple(r.values()) for r in rows]

        def named_results(self) -> list[dict[str, object]]:
            return self._rows

    class _FakeCh:
        def query(self, sql: str, parameters: dict[str, object] | None = None) -> _FakeRes:
            if "FROM raw_ozon_cis_buyouts" in sql:
                return _FakeRes(
                    [
                        {
                            "day": date(2026, 10, 15),
                            "posting_number": "P-CIS-1",
                            "sku": "12345",
                            "offer_id": "OFF-CIS-1",
                            "quantity": 100,
                            "seller_price": 1000,
                            "amount": 90000,
                            "commission": 10000,
                            "payout": 90000,
                            "payload": "",
                        }
                    ]
                )
            if "FROM raw_ozon_finance_ops" in sql:
                return _FakeRes([])
            if "FROM dim_offer_cost_history" in sql:
                return _FakeRes(
                    [
                        {
                            "offer_id": "OFF-CIS-1",
                            "effective_day": date(2026, 1, 1),
                            "cost_price_rub": 300.0,
                        },
                        {
                            "offer_id": "OFF-CIS-1",
                            "effective_day": date(2026, 12, 1),
                            "cost_price_rub": 500.0,
                        },
                    ]
                )
            if "FROM dim_product" in sql:
                return _FakeRes(
                    [
                        {
                            "product_id": "12345",
                            "offer_id": "OFF-CIS-1",
                            "cost": 500.0,
                            "is_confirmed_zero": 0,
                        }
                    ]
                )
            return _FakeRes([])

    adj = cis_adjustments(_FakeCh(), "ozon-1", date(2026, 10, 1), date(2026, 10, 31))
    assert adj["2026-10-15"]["cogs"] == Decimal("30000")


def test_is_ch_schema_missing_error_distinguishes_db_outages() -> None:
    """CODE-03: only UNKNOWN_TABLE / missing column is suppressed; outages propagate."""
    from app.db.ch import is_ch_schema_missing_error

    assert is_ch_schema_missing_error(RuntimeError("Code: 60. DB::Exception: UNKNOWN_TABLE"))
    assert is_ch_schema_missing_error(RuntimeError("Table default.foo doesn't exist"))
    assert not is_ch_schema_missing_error(ConnectionError("clickhouse refused"))
    assert not is_ch_schema_missing_error(TimeoutError("query timed out"))
    assert not is_ch_schema_missing_error(RuntimeError("HTTP 503 Service Unavailable"))


def test_next_updated_at_strictly_monotonic_within_same_second() -> None:
    """DATA-05: rapid create+update/delete within 1 second yields strictly newer DateTime."""
    from datetime import UTC, datetime

    from common.dates_msk import next_updated_at

    base = datetime.now(UTC).replace(microsecond=0)
    nxt = next_updated_at(base)
    assert nxt > base
    assert next_updated_at(nxt) > nxt
