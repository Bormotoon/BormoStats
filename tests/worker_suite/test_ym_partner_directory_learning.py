"""Unit tests for YM partnerId auto-learning from verified raw_ym_finance rows."""

from __future__ import annotations

from typing import Any

from app.tasks import ym_collect


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.result_rows = rows


class _FakeCH:
    def __init__(
        self,
        *,
        allowed_accounts: list[str],
        campaigns: list[tuple[Any, ...]] | None = None,
        finance_partners: list[tuple[Any, ...]] | None = None,
    ) -> None:
        self._allowed = allowed_accounts
        self._campaigns = campaigns or []
        self._finance = finance_partners or []

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
        if "FROM dim_account" in sql:
            return _FakeResult([(a, "default") for a in self._allowed])
        if "FROM raw_ym_campaigns" in sql:
            return _FakeResult(self._campaigns)
        if "FROM raw_ym_finance" in sql:
            return _FakeResult(self._finance)
        return _FakeResult([])


def test_partner_directory_learns_unambiguous_partner_id_from_finance() -> None:
    ch = _FakeCH(
        allowed_accounts=["149161721"],
        campaigns=[("149161721", "216884102", "149161721", '{"id": 149161721}')],
        finance_partners=[("149161721", "216884102", "216884101")],
    )
    partner_map, allowed, failed = ym_collect._load_ym_partner_directory(
        ch,
        [("149161721", "149161721")],
        business_id="216884102",
        organization_id="default",
    )
    assert not failed
    assert allowed == {"149161721"}
    assert partner_map["216884101"] == {"149161721"}
    assert partner_map["149161721"] == {"149161721"}


def test_partner_directory_ignores_ambiguous_or_foreign_business_finance_rows() -> None:
    ch = _FakeCH(
        allowed_accounts=["111", "222"],
        campaigns=[],
        finance_partners=[
            # Ambiguous across 2 accounts -> must NOT be auto-learned
            ("111", "900", "555"),
            ("222", "900", "555"),
            # Foreign business -> must NOT be auto-learned
            ("111", "999", "777"),
            # Clean unambiguous mapping for account 222
            ("222", "900", "888"),
        ],
    )
    partner_map, allowed, failed = ym_collect._load_ym_partner_directory(
        ch,
        [("111", "111"), ("222", "222")],
        business_id="900",
        organization_id="default",
    )
    assert not failed
    assert allowed == {"111", "222"}
    assert "555" not in partner_map
    assert "777" not in partner_map
    assert partner_map["888"] == {"222"}
