"""Regression tests for YM united-netting routing, ID separation, and diagnostics."""

from __future__ import annotations

import contextlib
import csv
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from app.tasks import ym_collect
from app.utils import marketplace_credentials as mc

from common.marketplace_credentials import Connection

FIXTURE_DIR = (
    Path(__file__).resolve().parents[2] / "docs" / "collaborators" / "231226" / "BormoStats-YM"
)


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self.result_rows = rows or []


class _FakeRedis:
    def __init__(self) -> None:
        self.keys: dict[str, Any] = {}

    def get(self, k: str) -> Any:
        return self.keys.get(k)

    def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None) -> bool:
        if nx and k in self.keys:
            return False
        self.keys[k] = v
        return True

    def delete(self, k: str) -> None:
        self.keys.pop(k, None)


@contextlib.contextmanager
def _noop_lock(*_a: Any, **_kw: Any) -> Any:
    yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()


def _load_fixture_csv(name: str) -> list[dict[str, str]]:
    path = FIXTURE_DIR / name
    if not path.exists():
        pytest.skip(f"Local collaborator fixture not present: {path.name}")
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _load_fixture_accounts() -> list[dict[str, Any]]:
    path = FIXTURE_DIR / "accounts.json"
    if not path.exists():
        pytest.skip(f"Local collaborator fixture not present: {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _two_shop_conn() -> dict[str, Connection]:
    return {
        "wb": Connection("wb", "default", "default", "env", {}),
        "ozon": Connection("ozon", "default", "default", "env", {}),
        "ym": Connection(
            "ym",
            "10001",
            "default",
            "managed",
            {
                "YM_API_KEY": "secret-token-never-log",
                "YM_BUSINESS_ID": "30001",
                "YM_CAMPAIGN_ID": "10001,10002",
                "YM_API_KEY_PRICING": "",
                "YM_API_KEY_REVIEWS": "",
            },
            revision=1,
            campaign_accounts={"10001": "10001", "10002": "10002"},
        ),
    }


class _FakeClickHouse:
    def __init__(
        self,
        *,
        campaign_rows: list[tuple[str, str, str, str]] | None = None,
        order_rows: list[tuple[int, str]] | None = None,
        dim_accounts: list[tuple[str, str]] | None = None,
        fail_campaigns: bool = False,
        fail_orders: bool = False,
        has_sales: bool = True,
    ) -> None:
        self.campaign_rows = campaign_rows or []
        self.order_rows = order_rows or []
        self.dim_accounts = dim_accounts or [("10001", "default"), ("10002", "default")]
        self.fail_campaigns = fail_campaigns
        self.fail_orders = fail_orders
        self.has_sales = has_sales

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
        params = parameters or {}
        if "FROM dim_account" in sql:
            aids = set(params.get("aids") or [])
            return _FakeResult([(a, o) for a, o in self.dim_accounts if not aids or a in aids])
        if "FROM raw_ym_campaigns" in sql:
            if self.fail_campaigns:
                raise RuntimeError("clickhouse raw_ym_campaigns unavailable")
            aids = set(params.get("aids") or [])
            return _FakeResult([r for r in self.campaign_rows if not aids or r[0] in aids])
        if "SELECT DISTINCT order_id, account_id FROM raw_ym_orders" in sql:
            if self.fail_orders:
                raise RuntimeError("clickhouse raw_ym_orders unavailable")
            aids = set(params.get("aids") or [])
            oids = set(params.get("oids") or [])
            return _FakeResult(
                [(oid, aid) for oid, aid in self.order_rows if aid in aids and oid in oids]
            )
        if "SELECT count() FROM raw_ym_orders" in sql or "SELECT count() FROM stg_sales" in sql:
            return _FakeResult([(1 if self.has_sales else 0,)])
        return _FakeResult([])


def _run_netting_test(
    monkeypatch: pytest.MonkeyPatch,
    *,
    report_rows: list[dict[str, Any]],
    ch: _FakeClickHouse,
    account_id: str | None = "10001",
) -> tuple[
    dict[str, Any], dict[str, list[dict[str, Any]]], list[tuple[str, str]], list[dict[str, Any]]
]:
    inserted: dict[str, list[dict[str, Any]]] = defaultdict(list)
    watermarks_set: list[tuple[str, str]] = []
    task_logs: list[dict[str, Any]] = []

    class FakeClient:
        def generate_and_fetch_report(
            self, report_type: str, body: dict[str, Any], **kw: Any
        ) -> list[dict[str, Any]]:
            assert report_type == "united-netting"
            return list(report_rows)

        def generate_and_fetch_multisheet_report(self, *_a: Any, **_k: Any) -> dict[str, Any]:
            return {}

        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(mc, "snapshot", _two_shop_conn)
    monkeypatch.setattr(ym_collect, "_client", lambda: FakeClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: ch)
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(ym_collect, "lock_scope", _noop_lock)
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a, **_k: None)
    monkeypatch.setattr(ym_collect, "_enrich_product_ids", lambda _c, rows, **_k: rows)
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *_a, **_k: datetime(2026, 12, 1, tzinfo=UTC),
    )
    monkeypatch.setattr(
        ym_collect,
        "set_watermark",
        lambda _ch, src, aid, _ts: watermarks_set.append((src, aid)),
    )
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda _ch, table, _cols, rows: inserted[table].extend(rows) or len(rows),
    )
    monkeypatch.setattr(
        ym_collect,
        "log_task_run",
        lambda _ch, task, run_id, started, status, rows, msg, meta=None: task_logs.append(
            {"task": task, "status": status, "rows": rows, "msg": msg, "meta": meta or {}}
        ),
    )
    res = mc.marketplace_task("ym")(
        lambda: ym_collect._collect_business_report(
            "ym_finance_recent",
            "united-netting",
            30,
            "raw_ym_finance",
            ym_collect.FINANCE_COLUMNS,
            ym_collect.parse_united_netting,
            date_from=date(2026, 11, 23),
            date_to=date(2026, 12, 22),
            account_id=account_id,
        )
    )()
    return res, inserted, watermarks_set, task_logs


def test_tz_scenario_1_confirmed_partner_link_c1_differs_from_p1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 (20001) -> A1 (10001) confirmed in directory, C1 (10001) != P1."""
    rows = _load_fixture_csv("transaction_date.csv")
    orders = [(int(r["order_id"]), r["account_id"]) for r in _load_fixture_csv("orders.csv")]
    ch = _FakeClickHouse(
        campaign_rows=[
            ("10001", "30001", "10001", json.dumps({"id": 10001, "partnerId": 20001})),
            ("10002", "30001", "10002", json.dumps({"id": 10002, "partnerId": 20002})),
        ],
        order_rows=orders,
    )

    res, inserted, watermarks_set, _ = _run_netting_test(
        monkeypatch, report_rows=rows, ch=ch, account_id="10001"
    )
    assert res["status"] == "success"
    stats = res["ingestion_stats"]
    assert stats["file_rows"] == 1261
    assert stats["routed_rows"] == 1261
    assert stats["other_shop_rows"] == 0
    assert stats["unmatched_rows"] == 0
    assert stats["conflict_rows"] == 0
    assert stats["read_rows"] == 1261
    assert stats["accepted_money"] == 892
    assert stats["accepted_bonus"] == 355
    assert stats["cancelled_money"] == 14
    assert stats["rejected"] == 0
    assert len(inserted["raw_ym_finance"]) == 892
    assert len(inserted["raw_ym_netting_bonuses"]) == 355
    assert ("ym_finance", "10001") in watermarks_set


def test_tz_scenario_2_no_partner_link_order_owner_fallback_and_partial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No P1 -> A1 link in directory: 1259 order-linked rows route; 2 without order unmatched."""
    rows = _load_fixture_csv("transaction_date.csv")
    orders = [(int(r["order_id"]), r["account_id"]) for r in _load_fixture_csv("orders.csv")]
    ch = _FakeClickHouse(
        campaign_rows=[
            ("10001", "30001", "10001", json.dumps({"id": 10001})),
            ("10002", "30001", "10002", json.dumps({"id": 10002})),
        ],
        order_rows=orders,
    )

    res, inserted, watermarks_set, _ = _run_netting_test(
        monkeypatch, report_rows=rows, ch=ch, account_id="10001"
    )
    assert res["status"] == "partial"
    assert res["reason"] == "partial_routing_unmatched_or_conflicted"
    stats = res["ingestion_stats"]
    assert stats["file_rows"] == 1261
    assert stats["routed_rows"] == 1259
    assert stats["other_shop_rows"] == 0
    assert stats["unmatched_rows"] == 2
    assert stats["conflict_rows"] == 0
    assert stats["routing_reasons"] == {"unmatched_no_order": 2}
    assert (
        stats["routed_rows"]
        + stats["other_shop_rows"]
        + stats["unmatched_rows"]
        + stats["conflict_rows"]
        == stats["file_rows"]
    )
    assert stats["read_rows"] == 1259
    assert stats["accepted_money"] == 890
    assert stats["accepted_bonus"] == 355
    assert stats["cancelled_money"] == 14
    assert stats["rejected"] == 0
    assert len(inserted["raw_ym_finance"]) == 890
    assert len(inserted["raw_ym_netting_bonuses"]) == 355
    # Watermark MUST NOT advance on partial routing
    assert watermarks_set == []


def test_tz_scenario_3_foreign_business_conflicts_two_owners_and_directory_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero erroneous publications and distinct reasons for every failure mode."""
    base_row = {
        "TRANSACTION_DATE": "2026-12-01",
        "TRANSACTION_ID": "",
        "SHOP_SKU": "SKU-1",
        "TRANSACTION_SUM": "-100",
        "TRANSACTION_TYPE": "Удержание",
        "TRANSACTION_SOURCE": "Оплата услуг Маркета",
        "PAYMENT_STATUS": "Удержан из платежей покупателей",
    }
    problem_rows = [
        # 1. Foreign business
        {**base_row, "BUSINESS_ID": "99999", "PARTNER_ID": "20001", "ORDER_ID": "70000001"},
        # 2. Conflict: partner P1 (A1) vs order owned by A2
        {**base_row, "BUSINESS_ID": "30001", "PARTNER_ID": "20001", "ORDER_ID": "70000002"},
        # 3. Ambiguous order owner: order owned by BOTH A1 and A2
        {**base_row, "BUSINESS_ID": "30001", "PARTNER_ID": "29999", "ORDER_ID": "70000003"},
        # 4. Explicit campaign A1 vs partner P2 (A2)
        {
            **base_row,
            "BUSINESS_ID": "30001",
            "CAMPAIGN_ID": "10001",
            "PARTNER_ID": "20002",
            "ORDER_ID": "",
        },
    ]
    ch = _FakeClickHouse(
        campaign_rows=[
            ("10001", "30001", "10001", json.dumps({"id": 10001, "partnerId": 20001})),
            ("10002", "30001", "10002", json.dumps({"id": 10002, "partnerId": 20002})),
        ],
        order_rows=[
            (70000001, "10001"),
            (70000002, "10002"),
            (70000003, "10001"),
            (70000003, "10002"),
        ],
    )
    res, inserted, watermarks_set, _ = _run_netting_test(
        monkeypatch, report_rows=problem_rows, ch=ch, account_id=None
    )
    assert res["status"] == "partial"
    assert res["reason"] == "all_rows_unmatched_or_conflicted"
    assert inserted["raw_ym_finance"] == []
    assert watermarks_set == []
    stats = res["ingestion_stats"]
    assert stats["file_rows"] == 4
    assert stats["routed_rows"] == 0
    assert stats["other_shop_rows"] == 1
    assert stats["conflict_rows"] == 3
    assert stats["routing_reasons"] == {
        "foreign_business": 1,
        "partner_order_conflict": 1,
        "ambiguous_order_owner": 1,
        "campaign_partner_conflict": 1,
    }

    # Directory lookup failure MUST defer even rows whose order_id matches A1
    ch_fail = _FakeClickHouse(
        order_rows=[(70000001, "10001")],
        fail_campaigns=True,
    )
    res_fail, inserted_fail, wm_fail, _ = _run_netting_test(
        monkeypatch,
        report_rows=[
            {**base_row, "BUSINESS_ID": "30001", "PARTNER_ID": "20001", "ORDER_ID": "70000001"}
        ],
        ch=ch_fail,
        account_id="10001",
    )
    assert res_fail["status"] == "partial"
    assert res_fail["reason"] == "routing_directory_unavailable"
    assert inserted_fail["raw_ym_finance"] == []
    assert wm_fail == []
    assert res_fail["ingestion_stats"]["directory_lookup_failed"] is True
    assert res_fail["ingestion_stats"]["routing_reasons"] == {"directory_lookup_failed": 1}


def test_tz_scenario_4_reimport_shuffled_order_preserves_multiplicity_no_doubling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-importing same file reversed produces identical ReplacingMergeTree keys and sums."""
    rows = _load_fixture_csv("transaction_date.csv")
    orders = [(int(r["order_id"]), r["account_id"]) for r in _load_fixture_csv("orders.csv")]
    ch = _FakeClickHouse(
        campaign_rows=[
            ("10001", "30001", "10001", json.dumps({"id": 10001, "partnerId": 20001})),
        ],
        order_rows=orders,
    )

    _, ins1, _, _ = _run_netting_test(monkeypatch, report_rows=rows, ch=ch, account_id="10001")
    _, ins2, _, _ = _run_netting_test(
        monkeypatch, report_rows=list(reversed(rows)), ch=ch, account_id="10001"
    )

    def _dedup_table(table_rows: list[dict[str, Any]]) -> dict[tuple[str, Any, str], float]:
        # Simulate ReplacingMergeTree(ingested_at) ORDER BY (account_id, event_date, transaction_id)
        out: dict[tuple[str, Any, str], float] = {}
        for r in table_rows:
            out[(r["account_id"], r["event_date"], r["transaction_id"])] = float(r["amount"])
        return out

    m1 = _dedup_table(ins1["raw_ym_finance"])
    m2 = _dedup_table(ins2["raw_ym_finance"])
    m_both = _dedup_table(ins1["raw_ym_finance"] + ins2["raw_ym_finance"])
    assert len(m1) == 892
    assert set(m1) == set(m2) == set(m_both)
    assert (
        round(sum(m1.values()), 2) == round(sum(m2.values()), 2) == round(sum(m_both.values()), 2)
    )

    b1 = _dedup_table(ins1["raw_ym_netting_bonuses"])
    b2 = _dedup_table(ins2["raw_ym_netting_bonuses"])
    b_both = _dedup_table(ins1["raw_ym_netting_bonuses"] + ins2["raw_ym_netting_bonuses"])
    assert len(b1) == 355
    assert set(b1) == set(b2) == set(b_both)
    assert (
        round(sum(b1.values()), 2) == round(sum(b2.values()), 2) == round(sum(b_both.values()), 2)
    )


def test_tz_scenario_5_csv_vs_json_single_vs_all_shops_and_truly_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CSV & JSON share identical ID rules; single-shop vs business-wide; empty file vs filtered."""
    ch = _FakeClickHouse(
        campaign_rows=[
            ("10001", "30001", "10001", json.dumps({"id": 10001, "partnerId": 20001})),
            ("10002", "30001", "10002", json.dumps({"id": 10002, "partnerId": 20002})),
        ],
        has_sales=True,
    )
    csv_rows = [
        {
            "BUSINESS_ID": "30001",
            "PARTNER_ID": "20001",
            "TRANSACTION_DATE": "2026-12-01",
            "TRANSACTION_ID": "tx-a1",
            "ORDER_ID": "",
            "SHOP_SKU": "S1",
            "TRANSACTION_SUM": "-10",
            "TRANSACTION_TYPE": "Удержание",
            "TRANSACTION_SOURCE": "Оплата услуг Маркета",
            "PAYMENT_STATUS": "Удержан",
        },
        {
            "BUSINESS_ID": "30001",
            "CAMPAIGN_ID": "10002",
            "TRANSACTION_DATE": "2026-12-01",
            "TRANSACTION_ID": "tx-a2",
            "ORDER_ID": "",
            "SHOP_SKU": "S2",
            "TRANSACTION_SUM": "-20",
            "TRANSACTION_TYPE": "Удержание",
            "TRANSACTION_SOURCE": "Оплата услуг Маркета",
            "PAYMENT_STATUS": "Удержан",
        },
    ]
    json_rows = [
        {
            "businessId": 30001,
            "partnerId": 20001,
            "transactionDate": "2026-12-01",
            "transactionId": "tx-a1",
            "shopSku": "S1",
            "transactionSum": -10,
            "transactionType": "Удержание",
            "transactionSource": "Оплата услуг Маркета",
            "paymentStatus": "Удержан",
        },
        {
            "businessId": 30001,
            "campaignId": 10002,
            "transactionDate": "2026-12-01",
            "transactionId": "tx-a2",
            "shopSku": "S2",
            "transactionSum": -20,
            "transactionType": "Удержание",
            "transactionSource": "Оплата услуг Маркета",
            "paymentStatus": "Удержан",
        },
    ]

    # Single shop (10001) out of 2 shops: A2 row goes to other_shop_rows, status stays success
    for payload in (csv_rows, json_rows):
        res_one, ins_one, _, _ = _run_netting_test(
            monkeypatch, report_rows=payload, ch=ch, account_id="10001"
        )
        assert res_one["status"] == "success"
        assert res_one["ingestion_stats"]["routed_rows"] == 1
        assert res_one["ingestion_stats"]["other_shop_rows"] == 1
        assert res_one["ingestion_stats"]["routing_reasons"] == {"other_shop": 1}
        assert [r["account_id"] for r in ins_one["raw_ym_finance"]] == ["10001"]

    # Business-wide (account_id=None): routes both shops without duplication
    res_all, ins_all, _, _ = _run_netting_test(
        monkeypatch, report_rows=json_rows, ch=ch, account_id=None
    )
    assert res_all["status"] == "success"
    assert Counter(r["account_id"] for r in ins_all["raw_ym_finance"]) == {"10001": 1, "10002": 1}

    # Truly empty file with existing sales -> empty_netting_with_sales (distinct from filtered!)
    res_empty, _, wm_empty, _ = _run_netting_test(
        monkeypatch, report_rows=[], ch=ch, account_id="10001"
    )
    assert res_empty["status"] == "partial"
    assert res_empty["reason"] == "empty_netting_with_sales"
    assert res_empty["ingestion_stats"]["file_rows"] == 0
    assert wm_empty == []
