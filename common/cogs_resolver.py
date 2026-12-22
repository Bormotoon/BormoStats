"""Pure-math COGS resolver supporting flat, FIFO, and weighted-average batch costing.

Zero I/O: accepts immutable/plain dataclasses and computes Decimal-exact COGS
using ``ROUND_HALF_UP`` quantized to ``0.01`` RUB for monetary totals and
``0.0001`` RUB for intermediate unit costs.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

CogsMethod = Literal["flat", "fifo", "weighted_avg"]

ZERO = Decimal("0")
CENT = Decimal("0.01")
UNIT_QUANT = Decimal("0.0001")
QTY_QUANT = Decimal("0.000001")


def _d(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _q2(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _q4(value: Decimal) -> Decimal:
    return value.quantize(UNIT_QUANT, rounding=ROUND_HALF_UP)


@dataclass
class BatchLot:
    """In-memory supply batch lot eligible for FIFO / weighted-average consumption."""

    batch_id: str
    batch_date: date
    marketplace: str = ""
    account_id: str = ""
    product_id: str = ""
    offer_id: str = ""
    stage: str = "own_warehouse"
    qty_initial: Decimal = ZERO
    qty_remaining: Decimal = ZERO
    unit_landed_cost_rub: Decimal = ZERO

    def __post_init__(self) -> None:
        self.marketplace = (self.marketplace or "").strip().lower()
        self.account_id = (self.account_id or "").strip()
        self.product_id = (self.product_id or "").strip()
        self.offer_id = (self.offer_id or "").strip()
        self.stage = (self.stage or "own_warehouse").strip().lower()
        self.qty_initial = _d(self.qty_initial)
        self.qty_remaining = _d(self.qty_remaining)
        self.unit_landed_cost_rub = _d(self.unit_landed_cost_rub)

    def copy(self) -> BatchLot:
        return BatchLot(
            batch_id=self.batch_id,
            batch_date=self.batch_date,
            marketplace=self.marketplace,
            account_id=self.account_id,
            product_id=self.product_id,
            offer_id=self.offer_id,
            stage=self.stage,
            qty_initial=self.qty_initial,
            qty_remaining=self.qty_remaining,
            unit_landed_cost_rub=self.unit_landed_cost_rub,
        )


@dataclass(frozen=True)
class InventoryEvent:
    """Normalized sale or return event to resolve COGS against."""

    event_date: date
    marketplace: str
    account_id: str
    product_id: str
    offer_id: str
    qty: Decimal
    is_return: bool = False
    order_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "marketplace", (self.marketplace or "").strip().lower())
        object.__setattr__(self, "account_id", (self.account_id or "").strip())
        object.__setattr__(self, "product_id", (self.product_id or "").strip())
        object.__setattr__(self, "offer_id", (self.offer_id or "").strip())
        object.__setattr__(self, "qty", _d(self.qty))
        object.__setattr__(self, "order_id", (self.order_id or "").strip())


@dataclass
class CogsResolutionResult:
    """COGS resolution result for a SKU or group of events."""

    total_cogs_rub: Decimal | None
    unit_cost_rub: Decimal | None
    method_used: CogsMethod
    batch_covered_qty: Decimal = ZERO
    fallback_qty: Decimal = ZERO
    fallback_used: bool = False
    lot_consumptions: list[tuple[str, Decimal, Decimal]] = field(default_factory=list)


def _lot_specificity(lot: BatchLot, event: InventoryEvent) -> int | None:
    """Return specificity rank (2=account, 1=marketplace, 0=shared) or None if ineligible."""
    if lot.stage not in ("own_warehouse", "mp_warehouse"):
        return None
    if lot.batch_date > event.event_date:
        return None

    sku_match = bool(event.offer_id and lot.offer_id and lot.offer_id == event.offer_id) or bool(
        event.product_id and lot.product_id and lot.product_id == event.product_id
    )
    if not sku_match:
        return None

    if lot.marketplace == "":
        return 0
    if lot.marketplace != event.marketplace:
        return None
    if lot.account_id == "":
        return 1
    if lot.account_id == event.account_id:
        return 2
    return None


def _eligible_lots(lots: list[BatchLot], event: InventoryEvent) -> list[tuple[int, BatchLot]]:
    matched: list[tuple[int, BatchLot]] = []
    for lot in lots:
        spec = _lot_specificity(lot, event)
        if spec is not None:
            matched.append((spec, lot))
    return matched


@dataclass
class _Accumulator:
    total_cogs: Decimal = ZERO
    batch_covered_qty: Decimal = ZERO
    fallback_qty: Decimal = ZERO
    fallback_used: bool = False
    missing_fallback: bool = False
    net_qty: Decimal = ZERO
    lot_consumptions: list[tuple[str, Decimal, Decimal]] = field(default_factory=list)


def _resolve_flat_group(
    events: list[InventoryEvent],
    flat_unit_cost: Decimal | None,
) -> CogsResolutionResult:
    net_qty = ZERO
    for ev in events:
        if ev.qty == ZERO:
            continue
        if ev.is_return or ev.qty < ZERO:
            net_qty -= abs(ev.qty)
        else:
            net_qty += ev.qty
    if net_qty == ZERO:
        return CogsResolutionResult(
            total_cogs_rub=Decimal("0.00"),
            unit_cost_rub=None,
            method_used="flat",
            batch_covered_qty=ZERO,
            fallback_qty=ZERO,
            fallback_used=False,
        )
    if flat_unit_cost is None:
        return CogsResolutionResult(
            total_cogs_rub=None,
            unit_cost_rub=None,
            method_used="flat",
            batch_covered_qty=ZERO,
            fallback_qty=net_qty,
            fallback_used=True,
        )
    flat_d = _d(flat_unit_cost)
    total = _q2(flat_d * net_qty)
    return CogsResolutionResult(
        total_cogs_rub=total,
        unit_cost_rub=_q4(flat_d),
        method_used="flat",
        batch_covered_qty=ZERO,
        fallback_qty=net_qty,
        fallback_used=True,
    )


def _finalize_accumulator(acc: _Accumulator, method: CogsMethod) -> CogsResolutionResult:
    if acc.missing_fallback:
        return CogsResolutionResult(
            total_cogs_rub=None,
            unit_cost_rub=None,
            method_used=method,
            batch_covered_qty=acc.batch_covered_qty,
            fallback_qty=acc.fallback_qty,
            fallback_used=acc.fallback_used,
            lot_consumptions=acc.lot_consumptions,
        )
    total = _q2(acc.total_cogs)
    unit_cost = _q4(total / acc.net_qty) if acc.net_qty > ZERO else None
    return CogsResolutionResult(
        total_cogs_rub=total,
        unit_cost_rub=unit_cost,
        method_used=method,
        batch_covered_qty=acc.batch_covered_qty,
        fallback_qty=acc.fallback_qty,
        fallback_used=acc.fallback_used,
        lot_consumptions=acc.lot_consumptions,
    )


def _deduct_lot(
    lot: BatchLot,
    take: Decimal,
    unit_rate: Decimal,
    acc: _Accumulator,
    ev: InventoryEvent,
    order_stacks: dict[tuple[str, str, str, str], list[tuple[str | None, Decimal, Decimal]]],
    sku_stacks: dict[tuple[str, str, str], list[tuple[str | None, Decimal, Decimal]]],
    sku_token: tuple[str, str, str],
    lot_value_remaining: dict[str, Decimal] | None = None,
    val_delta_override: Decimal | None = None,
    stack_unit_rate: Decimal | None = None,
) -> Decimal:
    if take <= ZERO:
        return ZERO
    lot.qty_remaining -= take
    cost_delta = val_delta_override if val_delta_override is not None else (take * unit_rate)
    if lot_value_remaining is not None:
        lot_value_remaining[lot.batch_id] -= cost_delta
    acc.total_cogs += cost_delta
    acc.batch_covered_qty += take
    acc.lot_consumptions.append((lot.batch_id, take, cost_delta))
    entry_rate = stack_unit_rate if stack_unit_rate is not None else unit_rate
    entry: tuple[str | None, Decimal, Decimal] = (lot.batch_id, take, entry_rate)
    if ev.order_id:
        order_stacks[
            (
                ev.marketplace,
                ev.account_id,
                ev.offer_id or ev.product_id,
                ev.order_id,
            )
        ].append(entry)
    sku_stacks[sku_token].append(entry)
    return take


def resolve_cogs_multi_sku[KeyT: Hashable](
    events_with_keys: list[tuple[KeyT, InventoryEvent]],
    lots: list[BatchLot],
    *,
    method: CogsMethod,
    flat_unit_costs: dict[KeyT, Decimal | None],
) -> dict[KeyT, CogsResolutionResult]:
    """Resolve COGS chronologically across multiple SKUs sharing the same lot pool."""
    grouped_events: dict[KeyT, list[InventoryEvent]] = defaultdict(list)
    for key, ev in events_with_keys:
        grouped_events[key].append(ev)

    if method == "flat":
        return {
            key: _resolve_flat_group(evs, flat_unit_costs.get(key))
            for key, evs in grouped_events.items()
        }

    pool = [lot.copy() for lot in lots]
    lots_by_id = {lot.batch_id: lot for lot in pool}
    lot_value_remaining: dict[str, Decimal] = {
        lot.batch_id: lot.qty_remaining * lot.unit_landed_cost_rub for lot in pool
    }
    accs: dict[KeyT, _Accumulator] = {key: _Accumulator() for key in grouped_events}

    # Stack entries: (batch_id | None if fallback, qty_taken, unit_cost_rub)
    order_stacks: dict[tuple[str, str, str, str], list[tuple[str | None, Decimal, Decimal]]] = (
        defaultdict(list)
    )
    sku_stacks: dict[tuple[str, str, str], list[tuple[str | None, Decimal, Decimal]]] = defaultdict(
        list
    )

    indexed = list(enumerate(events_with_keys))
    indexed.sort(
        key=lambda pair: (
            pair[1][1].event_date,
            1 if (pair[1][1].is_return or pair[1][1].qty < ZERO) else 0,
            pair[0],
        )
    )

    for _, (key, ev) in indexed:
        if ev.qty == ZERO:
            continue
        acc = accs[key]
        flat_cost_raw = flat_unit_costs.get(key)
        flat_cost = _d(flat_cost_raw) if flat_cost_raw is not None else None
        is_ret = ev.is_return or ev.qty < ZERO
        sku_token = (ev.marketplace, ev.account_id, ev.offer_id or ev.product_id)

        if not is_ret:
            qty_needed = ev.qty
            acc.net_qty += qty_needed
            matched = _eligible_lots(pool, ev)

            if method == "fifo":
                available = [(spec, lot) for spec, lot in matched if lot.qty_remaining > ZERO]
                available.sort(key=lambda pair: (pair[1].batch_date, -pair[0], pair[1].batch_id))
                remaining_need = qty_needed
                for _spec, lot in available:
                    if remaining_need <= ZERO:
                        break
                    take = min(remaining_need, lot.qty_remaining)
                    if take <= ZERO:
                        continue
                    lot.qty_remaining -= take
                    cost_delta = take * lot.unit_landed_cost_rub
                    lot_value_remaining[lot.batch_id] -= cost_delta
                    acc.total_cogs += cost_delta
                    acc.batch_covered_qty += take
                    acc.lot_consumptions.append((lot.batch_id, take, cost_delta))
                    entry = (lot.batch_id, take, lot.unit_landed_cost_rub)
                    if ev.order_id:
                        order_stacks[
                            (
                                ev.marketplace,
                                ev.account_id,
                                ev.offer_id or ev.product_id,
                                ev.order_id,
                            )
                        ].append(entry)
                    sku_stacks[sku_token].append(entry)
                    remaining_need -= take

                if remaining_need > ZERO:
                    acc.fallback_used = True
                    acc.fallback_qty += remaining_need
                    if flat_cost is None:
                        acc.missing_fallback = True
                    else:
                        fb_cost = remaining_need * flat_cost
                        acc.total_cogs += fb_cost
                        fb_entry = (None, remaining_need, flat_cost)
                        if ev.order_id:
                            order_stacks[
                                (
                                    ev.marketplace,
                                    ev.account_id,
                                    ev.offer_id or ev.product_id,
                                    ev.order_id,
                                )
                            ].append(fb_entry)
                        sku_stacks[sku_token].append(fb_entry)

            else:  # weighted_avg
                available_wa = [lot for _spec, lot in matched if lot.qty_remaining > ZERO]
                available_wa.sort(key=lambda lot: (lot.batch_date, lot.batch_id))
                pool_qty = sum((lot.qty_remaining for lot in available_wa), ZERO)
                covered = min(qty_needed, pool_qty)
                if covered > ZERO and pool_qty > ZERO:
                    pool_val = sum(
                        (lot_value_remaining[lot.batch_id] for lot in available_wa),
                        ZERO,
                    )
                    wa_cost = pool_val / pool_qty
                    left_to_deduct = covered
                    for idx_lot, lot in enumerate(available_wa):
                        if left_to_deduct <= ZERO:
                            break
                        old_qty = lot.qty_remaining
                        if idx_lot == len(available_wa) - 1:
                            take = min(old_qty, left_to_deduct)
                        else:
                            share = (covered * old_qty / pool_qty).quantize(
                                QTY_QUANT, rounding=ROUND_HALF_UP
                            )
                            take = min(old_qty, left_to_deduct, share)
                        if take <= ZERO:
                            continue
                        if take == old_qty:
                            lot_val_delta = lot_value_remaining[lot.batch_id]
                        else:
                            lot_val_delta = lot_value_remaining[lot.batch_id] * (take / old_qty)
                        unit_rate = (lot_val_delta / take) if take > ZERO else wa_cost
                        left_to_deduct -= _deduct_lot(
                            lot,
                            take,
                            unit_rate,
                            acc,
                            ev,
                            order_stacks,
                            sku_stacks,
                            sku_token,
                            lot_value_remaining=lot_value_remaining,
                            val_delta_override=lot_val_delta,
                            stack_unit_rate=wa_cost,
                        )

                    if left_to_deduct > ZERO:
                        for lot in available_wa:
                            if left_to_deduct <= ZERO:
                                break
                            if lot.qty_remaining <= ZERO:
                                continue
                            old_qty = lot.qty_remaining
                            take = min(old_qty, left_to_deduct)
                            if take == old_qty:
                                lot_val_delta = lot_value_remaining[lot.batch_id]
                            else:
                                lot_val_delta = lot_value_remaining[lot.batch_id] * (take / old_qty)
                            unit_rate = (lot_val_delta / take) if take > ZERO else wa_cost
                            left_to_deduct -= _deduct_lot(
                                lot,
                                take,
                                unit_rate,
                                acc,
                                ev,
                                order_stacks,
                                sku_stacks,
                                sku_token,
                                lot_value_remaining=lot_value_remaining,
                                val_delta_override=lot_val_delta,
                                stack_unit_rate=wa_cost,
                            )

                uncovered = qty_needed - covered
                if uncovered > ZERO:
                    acc.fallback_used = True
                    acc.fallback_qty += uncovered
                    if flat_cost is None:
                        acc.missing_fallback = True
                    else:
                        fb_cost = uncovered * flat_cost
                        acc.total_cogs += fb_cost
                        fb_entry = (None, uncovered, flat_cost)
                        if ev.order_id:
                            order_stacks[
                                (
                                    ev.marketplace,
                                    ev.account_id,
                                    ev.offer_id or ev.product_id,
                                    ev.order_id,
                                )
                            ].append(fb_entry)
                        sku_stacks[sku_token].append(fb_entry)

        else:
            ret_qty = abs(ev.qty)
            acc.net_qty -= ret_qty
            remaining_ret = ret_qty

            order_key = (
                (ev.marketplace, ev.account_id, ev.offer_id or ev.product_id, ev.order_id)
                if ev.order_id
                else None
            )
            stack = order_stacks.get(order_key) if order_key else None

            # 1. Restore from exact matching sale order_id consumption in LIFO order
            if stack:
                while remaining_ret > ZERO and stack:
                    b_id, taken_q, unit_rate = stack.pop()
                    restore_q = min(remaining_ret, taken_q)
                    leftover_q = taken_q - restore_q
                    if leftover_q > ZERO:
                        stack.append((b_id, leftover_q, unit_rate))
                    if b_id is not None and b_id in lots_by_id:
                        lot = lots_by_id[b_id]
                        room = max(ZERO, lot.qty_initial - lot.qty_remaining)
                        lot_restore = min(restore_q, room)
                        if lot_restore > ZERO:
                            lot.qty_remaining += lot_restore
                            cost_credit = lot_restore * unit_rate
                            lot_value_remaining[lot.batch_id] += cost_credit
                            acc.total_cogs -= cost_credit
                            acc.batch_covered_qty -= lot_restore
                            acc.lot_consumptions.append((lot.batch_id, -lot_restore, -cost_credit))
                        overflow = restore_q - lot_restore
                        if overflow > ZERO:
                            acc.fallback_used = True
                            acc.fallback_qty -= overflow
                            if flat_cost is None:
                                acc.missing_fallback = True
                            else:
                                acc.total_cogs -= overflow * flat_cost
                    else:
                        acc.fallback_used = True
                        acc.fallback_qty -= restore_q
                        acc.total_cogs -= restore_q * unit_rate
                    remaining_ret -= restore_q

            # 2. Unlinked return: restore to most recently consumed eligible lot
            if remaining_ret > ZERO:
                recent_stack = sku_stacks.get(sku_token)
                matched_ids = {lot.batch_id for _s, lot in _eligible_lots(pool, ev)}
                if recent_stack:
                    for idx in range(len(recent_stack) - 1, -1, -1):
                        if remaining_ret <= ZERO:
                            break
                        b_id, taken_q, unit_rate = recent_stack[idx]
                        if b_id is None or b_id not in matched_ids or taken_q <= ZERO:
                            continue
                        lot = lots_by_id[b_id]
                        room = max(ZERO, lot.qty_initial - lot.qty_remaining)
                        restore_q = min(remaining_ret, taken_q, room)
                        if restore_q <= ZERO:
                            continue
                        lot.qty_remaining += restore_q
                        recent_stack[idx] = (b_id, taken_q - restore_q, unit_rate)
                        cost_credit = restore_q * unit_rate
                        lot_value_remaining[lot.batch_id] += cost_credit
                        acc.total_cogs -= cost_credit
                        acc.batch_covered_qty -= restore_q
                        acc.lot_consumptions.append((lot.batch_id, -restore_q, -cost_credit))
                        remaining_ret -= restore_q

            # 3. Restore remaining return qty to latest eligible lot up to event_date
            if remaining_ret > ZERO:
                matched = _eligible_lots(pool, ev)
                matched.sort(
                    key=lambda pair: (pair[1].batch_date, pair[0], pair[1].batch_id),
                    reverse=True,
                )
                if method == "weighted_avg":
                    avail_for_wa = [lot for _s, lot in matched if lot.qty_remaining > ZERO]
                    wa_rate: Decimal | None = None
                    if avail_for_wa:
                        pq = sum((lot.qty_remaining for lot in avail_for_wa), ZERO)
                        pv = sum(
                            (lot_value_remaining[lot.batch_id] for lot in avail_for_wa),
                            ZERO,
                        )
                        if pq > ZERO:
                            wa_rate = pv / pq
                    for _spec, lot in matched:
                        if remaining_ret <= ZERO:
                            break
                        room = max(ZERO, lot.qty_initial - lot.qty_remaining)
                        restore_q = min(remaining_ret, room)
                        if restore_q <= ZERO:
                            continue
                        rate_to_use = wa_rate if wa_rate is not None else lot.unit_landed_cost_rub
                        lot.qty_remaining += restore_q
                        cost_credit = restore_q * rate_to_use
                        lot_value_remaining[lot.batch_id] += cost_credit
                        acc.total_cogs -= cost_credit
                        acc.batch_covered_qty -= restore_q
                        acc.lot_consumptions.append((lot.batch_id, -restore_q, -cost_credit))
                        remaining_ret -= restore_q
                else:
                    for _spec, lot in matched:
                        if remaining_ret <= ZERO:
                            break
                        room = max(ZERO, lot.qty_initial - lot.qty_remaining)
                        restore_q = min(remaining_ret, room)
                        if restore_q <= ZERO:
                            continue
                        lot.qty_remaining += restore_q
                        cost_credit = restore_q * lot.unit_landed_cost_rub
                        lot_value_remaining[lot.batch_id] += cost_credit
                        acc.total_cogs -= cost_credit
                        acc.batch_covered_qty -= restore_q
                        acc.lot_consumptions.append((lot.batch_id, -restore_q, -cost_credit))
                        remaining_ret -= restore_q

            # 4. Any overflow beyond batch initial capacities goes to fallback rate
            if remaining_ret > ZERO:
                acc.fallback_used = True
                acc.fallback_qty -= remaining_ret
                if flat_cost is None:
                    acc.missing_fallback = True
                else:
                    acc.total_cogs -= remaining_ret * flat_cost

    return {key: _finalize_accumulator(acc, method) for key, acc in accs.items()}


def resolve_cogs_for_sku(
    events: list[InventoryEvent],
    lots: list[BatchLot],
    *,
    method: CogsMethod = "flat",
    flat_unit_cost: Decimal | None = None,
) -> CogsResolutionResult:
    """Resolve COGS for a single SKU's events against a list of supply batch lots."""
    if not events:
        return CogsResolutionResult(
            total_cogs_rub=Decimal("0.00"),
            unit_cost_rub=None,
            method_used=method,
            batch_covered_qty=ZERO,
            fallback_qty=ZERO,
            fallback_used=False,
        )
    key = "__sku__"
    res = resolve_cogs_multi_sku(
        [(key, ev) for ev in events],
        lots,
        method=method,
        flat_unit_costs={key: flat_unit_cost},
    )
    return res[key]
