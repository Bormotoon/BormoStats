from datetime import date
from decimal import Decimal

from app.services.article_economics_service import _verified_ym_settlement


def test_only_exact_verified_unassigned_settlements_are_excluded() -> None:
    day = date(2026, 11, 1)
    amount = Decimal("12.50")
    row = {"transaction_id": "t1", "act_id": "a1"}
    known = {("shop", "t1", day, "a1", amount)}
    assert _verified_ym_settlement(row, "shop", day, amount, known)
    assert not _verified_ym_settlement(row, "other", day, amount, known)
    assert not _verified_ym_settlement(row, "shop", day, Decimal("12"), known)
    assert not _verified_ym_settlement({**row, "order_id": 42}, "shop", day, amount, known)
    assert not _verified_ym_settlement(row, "shop", day, amount, set())
