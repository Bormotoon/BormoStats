"""Synthetic regression fixtures for finance-backed Ozon ad attribution."""

from decimal import Decimal as D  # noqa: N817

from common.article_economics import ZERO, AccrualEconomics


def _engine(*charges: tuple[str, str, str]) -> AccrualEconomics:
    engine = AccrualEconomics(collect_operations=True)
    for i, (day, campaign, amount) in enumerate(charges):
        engine.add(
            {
                "date": day,
                "unit_number": campaign,
                "accrual_id": f"operation-{i}",
                "total_amount": {"amount": amount},
                "non_item_fee": {"type_id": 41, "accrued": {"amount": amount}},
            }
        )
    engine.allocate()
    return engine


def _journal_total(engine: AccrualEconomics):
    return sum(
        (row["amount"] for row in engine.operation_log if row["participates_in_profit"]), ZERO
    )


def test_oversubscribed_campaign_does_not_award_cost_to_first_sku():
    requests = [("2026-12-01", "c1", "A", D(80)), ("2026-12-01", "c1", "B", D(80))]
    for rows in (requests, list(reversed(requests))):
        engine = _engine(("2026-12-01", "c1", "-100"))
        linked, _ = engine.bind_ad_costs(rows)
        assert linked == ZERO
        assert engine.ad_allocation_status == "partial"
        assert engine.ad_discrepancy == D(60)
        assert engine.rows["unallocated"]["marketing"] == D(100)
        assert engine.ad_reconciliation["ambiguous_campaigns"] == ["c1"]
        assert engine.net() == _journal_total(engine) == D(-100)


def test_same_day_confirmed_then_lagged_ambiguity_is_order_independent():
    requests = [
        ("2026-12-02", "c1", "A", D(20)),
        ("2026-12-01", "c1", "B", D(30)),
        ("2026-12-03", "c1", "C", D(50)),
        ("2026-12-03", "c1", "D", D(50)),
    ]
    snapshots = []
    for rows in (requests, list(reversed(requests))):
        engine = _engine(("2026-12-01", "c1", "-30"), ("2026-12-02", "c1", "-40"))
        linked, _ = engine.bind_ad_costs(rows)
        assert linked == D(50)
        assert engine.rows["unallocated"]["marketing"] == D(20)
        assert engine.rows["A"]["marketing"] == D(20)
        assert engine.rows["B"]["marketing"] == D(30)
        assert engine.ad_allocation_status == "partial"
        assert engine.net() == _journal_total(engine) == D(-70)
        snapshots.append(engine.operation_log)
    assert snapshots[0] == snapshots[1]


def test_confirmed_split_and_journal_entries_balance_by_sku():
    engine = _engine(("2026-12-01", "c1", "-100"))
    engine.bind_ad_costs([("2026-12-02", "c1", "A", D(60)), ("2026-12-02", "c1", "B", D(40))])
    assert engine.ad_allocation_status == "full"
    assert engine.ad_discrepancy == ZERO
    assert engine.rows["unallocated"]["marketing"] == ZERO
    assert engine.net() == _journal_total(engine) == D(-100)
    for sku in ("A", "B", "unallocated"):
        total = sum((row["amount"] for row in engine.operation_log if row["sku"] == sku), ZERO)
        assert total == -engine.rows[sku]["marketing"]
    assert len({row["event_pk"] for row in engine.operation_log if row["bucket"] == "A"}) == 4


def test_refund_does_not_reverse_another_campaign_for_same_sku():
    engine = _engine(("2026-12-01", "c1", "-100"))
    engine.bind_ad_costs([("2026-12-01", "c1", "A", D(100)), ("2026-12-01", "c2", "A", D(-25))])
    assert engine.rows["A"]["marketing"] == D(100)
    assert engine.ad_reconciliation["report_without_finance"] == ["c2"]
    assert engine.net() == _journal_total(engine) == D(-100)


def test_absent_report_does_not_claim_zero_spend():
    engine = _engine(("2026-12-01", "c1", "-100"))
    engine.bind_ad_costs([])
    assert engine.ad_allocation_status == "unallocated"
    assert engine.ad_reconciliation["finance_without_report"] == ["c1"]
    assert engine.ad_reconciliation["unallocated_rub"] == 100
    assert engine.net() == _journal_total(engine) == D(-100)


def test_original_order_date_controls_december_cutover():
    from common.article_economics import ozon_finance_regime

    assert ozon_finance_regime("2026-11-30T20:59:59Z") == "points"
    assert ozon_finance_regime("2026-11-30T21:00:00Z") == "net_fee"
    assert ozon_finance_regime("2026-12-01") == "unknown"
    assert ozon_finance_regime(None) == "unknown"


def test_ozon_eaeu_revenue_and_margin_denominators_are_distinct():
    from common.article_economics import metric_row

    r = metric_row(
        {
            "sales_qty": D(2),
            "cis_qty": D(1),
            "returns_qty": ZERO,
            "revenue": D(200),
            "commission": D(40),
            "eaeu_net": D(70),
            "cogs": D(150),
            "external": ZERO,
            "tax": ZERO,
            "revenue_excludes_eaeu": True,
        }
    )
    assert r["qty"] == D(3)
    assert r["revenue_unit"] == D(100)
    assert r["commission_pct"] == D("0.2")
    assert r["profit"] == D(80)
    assert r["margin_revenue_base"] == D(270)
    assert r["profit_pct"] == D(80) / D(270)


def test_fee_dictionary_overrides_legacy_type_bucket():
    from common.article_economics import category, ozon_fee_name

    name = ozon_fee_name(
        {"type_id": 77}, {"_bormostats_accrual_type_names": {"77": "Обратная логистика"}}
    )
    assert category(77, name) == "reverse_logistics"
    assert category(1, "Логистика") == "logistics"
    assert category(77, "Эквайринг") == "acquiring"


def test_eaeu_duplicate_and_signed_receipt_correction():
    e = AccrualEconomics(collect_operations=True)
    product = {
        "posting_number": "p-1",
        "sku": "123",
        "quantity": 1,
        "seller_price_per_instance": "100",
        "amount": "80",
    }
    e.add_buyouts("2026-12-01", {"products": [product]})
    e.add_buyouts("2026-12-02", {"products": [product]})
    e.add_buyouts("2026-12-03", {"products": [dict(product, amount="70")]})
    assert e.rows["123"]["sales_cis"] == D(1)
    assert e.rows["123"]["eaeu_net"] == D(70)
    assert e.raw_total == _journal_total(e) == D(70)
    e.add_buyouts("2026-12-04", {"products": [dict(product, quantity=2, amount="140")]})
    assert ("p-1", "123") in e.buyout_conflicts
    assert e.rows["123"]["sales_cis"] == D(1)


def test_report_refund_and_finance_net_cap_are_not_counted_twice():
    e = _engine(("2026-12-01", "c1", "-75"))
    e.bind_ad_costs(
        [
            ("2026-12-01", "c1", "A", D(100)),
            ("2026-12-02", "c1", "A", D(-25)),
        ]
    )
    assert e.rows["A"]["marketing"] == D(75)
    assert e.rows["unallocated"]["marketing"] == ZERO
    assert e.ad_allocation_status == "full"
    assert e.net() == _journal_total(e) == D(-75)
