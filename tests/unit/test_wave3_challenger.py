"""Challenger boundary, edge-case, idempotency, worker, and multi-tenant tests for Wave 3."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.config import Settings
from app.core.deps import get_app_settings, get_ch_client, get_query_cache
from app.main import app as real_app
from app.models.organization import OrgMemberRole
from app.services.bridge_service import BridgeService
from fastapi.testclient import TestClient

from common.cogs_resolver import BatchLot, InventoryEvent, resolve_cogs_for_sku
from common.financing_math import build_repayment_schedule, remaining_principal_as_of
from tests.unit.test_wave3_acceptance import _Wave3AcceptanceCH


class _ChallengerCH(_Wave3AcceptanceCH):
    """Extends the acceptance ClickHouse double with worker tasks and bridge connection state."""

    def __init__(self) -> None:
        super().__init__()
        self.actionable_tasks: list[dict[str, Any]] = []
        self.task_runs: list[dict[str, Any]] = []
        self.bridge_peers: list[dict[str, Any]] = [
            {
                "organization_id": "org-a",
                "peer_product": "bormosklad",
                "peer_base_url": "http://sklad.local",
                "peer_tenant_id": "t-sklad",
                "status": "active",
                "service_user_id": "u-svc",
                "encrypted_payload": "",
                "sync_options_json": "{}",
                "linked_skus_count": 0,
                "fbo_mirror_warehouses_count": 0,
                "last_synced_at": None,
                "last_error": "",
                "revision": 1,
                "updated_at": datetime.now(UTC).replace(microsecond=0),
            }
        ]
        self.responders.insert(0, self._challenger_respond)

    def command(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().command(sql, parameters, **kwargs)
        p = dict(parameters or {})
        if "INSERT INTO dim_actionable_task" in sql:
            self.actionable_tasks.append(dict(p))
        elif "INSERT INTO sys_task_runs" in sql:
            self.task_runs.append(dict(p))

    def _challenger_respond(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        oid = str(params.get("oid") or params.get("organization_id") or "org-a")
        if "FROM dim_organization" in sql:
            return [{"organization_id": "org-a"}]
        if "FROM dim_actionable_task" in sql:
            days = int(params.get("days") or 7)
            cutoff = datetime.now(UTC).replace(microsecond=0) - timedelta(days=days)
            out: list[dict[str, Any]] = []
            for t in self.actionable_tasks:
                if t["organization_id"] != oid or not t.get("dedupe_key"):
                    continue
                st = t.get("status")
                res_at = t.get("resolved_at")
                if st in ("open", "in_progress") or (
                    st == "dismissed" and res_at is not None and res_at >= cutoff
                ):
                    out.append({"dedupe_key": t["dedupe_key"]})
            return out
        if "FROM dim_cash_account" in sql:
            rows = [r for r in self.cash_accounts.values() if r["organization_id"] == oid]
            if "is_deleted = 0" in sql:
                rows = [r for r in rows if int(r.get("is_deleted", 0)) == 0]
            if "is_active = 1" in sql:
                rows = [r for r in rows if int(r.get("is_active", 1)) == 1]
            return rows
        if "FROM sys_bridge_connection" in sql:
            oid = str(params.get("oid") or "")
            return [p for p in self.bridge_peers if p["organization_id"] == oid]
        return None


@pytest.fixture
def challenger_env(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, _ChallengerCH, Any]]:
    import app.core.auth as auth_module

    ch = _ChallengerCH()
    real_app.dependency_overrides[get_ch_client] = lambda: ch
    real_app.dependency_overrides[get_query_cache] = lambda: None
    real_app.dependency_overrides[get_app_settings] = lambda: Settings(
        webhook_secret_key="challenger-secret",
        BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True,
    )
    orig_resolve = auth_module.resolve_auth_context
    state: dict[str, Any] = {"role": OrgMemberRole.admin, "org": "org-a"}

    def set_actor(role: OrgMemberRole, org: str = "org-a") -> None:
        state["role"] = role
        state["org"] = org

    monkeypatch.setattr(
        auth_module,
        "resolve_auth_context",
        lambda *_a, **_k: AuthContext(
            principal_id="u-challenger",
            organization_id=state["org"],
            role=state["role"],
            auth_method=AuthMethod.user_key,
            scopes=ROLE_SCOPES[state["role"]],
        ),
    )
    try:
        with TestClient(real_app) as client:
            yield client, ch, set_actor
    finally:
        auth_module.resolve_auth_context = orig_resolve
        real_app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 1. COGS Resolver Boundary & Regression Probes
# ---------------------------------------------------------------------------


def test_cogs_zero_negative_fractional_and_pool_specificity() -> None:
    lots = [
        BatchLot(
            "shared",
            date(2026, 12, 1),
            marketplace="",
            account_id="",
            product_id="p1",
            offer_id="SKU-1",
            qty_initial=Decimal("5.5"),
            qty_remaining=Decimal("5.5"),
            unit_landed_cost_rub=Decimal("100.00"),
        ),
        BatchLot(
            "mp-wb",
            date(2026, 12, 1),
            marketplace="wb",
            account_id="",
            product_id="p1",
            offer_id="SKU-1",
            qty_initial=Decimal("2.0"),
            qty_remaining=Decimal("2.0"),
            unit_landed_cost_rub=Decimal("200.00"),
        ),
        BatchLot(
            "acct-wb1",
            date(2026, 12, 1),
            marketplace="wb",
            account_id="wb-1",
            product_id="p1",
            offer_id="SKU-1",
            qty_initial=Decimal("1.0"),
            qty_remaining=Decimal("1.0"),
            unit_landed_cost_rub=Decimal("300.00"),
        ),
    ]
    res_zero = resolve_cogs_for_sku(
        [InventoryEvent(date(2026, 12, 2), "wb", "wb-1", "p1", "SKU-1", Decimal("0"))],
        lots,
        method="fifo",
        flat_unit_cost=Decimal("50"),
    )
    assert res_zero.total_cogs_rub == Decimal("0.00")

    # Tie date priority: account (1 @ 300) -> marketplace (2 @ 200) -> shared (0.5 @ 100)
    # Followed by negative-qty return of 1.5 -> restores 0.5 @ 100 + 1.0 @ 200 = 250
    res_mix = resolve_cogs_for_sku(
        [
            InventoryEvent(
                date(2026, 12, 2), "wb", "wb-1", "p1", "SKU-1", Decimal("3.5"), order_id="o1"
            ),
            InventoryEvent(
                date(2026, 12, 3),
                "wb",
                "wb-1",
                "p1",
                "SKU-1",
                Decimal("-1.5"),
                is_return=False,
                order_id="o1",
            ),
        ],
        lots,
        method="fifo",
        flat_unit_cost=Decimal("50"),
    )
    assert res_mix.total_cogs_rub == Decimal("500.00")


def test_cogs_partial_writeoff_return_exceeding_consumed_and_none_fallback() -> None:
    lots = [
        BatchLot(
            "pw-1",
            date(2026, 12, 1),
            marketplace="ozon",
            account_id="oz-1",
            offer_id="PW-1",
            qty_initial=Decimal("3"),
            qty_remaining=Decimal("2"),
            unit_landed_cost_rub=Decimal("200"),
        )
    ]
    # Sold 1 @ 200; return 4 restores 2 to lot capacity (1->3) and overflows 2 to fallback.
    res_none = resolve_cogs_for_sku(
        [
            InventoryEvent(date(2026, 12, 2), "ozon", "oz-1", "", "PW-1", Decimal("1")),
            InventoryEvent(
                date(2026, 12, 3), "ozon", "oz-1", "", "PW-1", Decimal("4"), is_return=True
            ),
        ],
        lots,
        method="fifo",
        flat_unit_cost=None,
    )
    assert res_none.total_cogs_rub is None
    assert res_none.fallback_used is True


def test_weighted_avg_proportional_deduction_preserves_covered_qty_when_last_lot_is_small() -> None:
    """Regression: weighted_avg must not drop covered qty when earlier share rounding leaves
    ``left_to_deduct > last_lot.qty_remaining`` while earlier lots still hold stock.
    """
    lots = [
        BatchLot(
            f"e{i}",
            date(2026, 12, 1),
            offer_id="WA-EDGE",
            qty_initial=Decimal("1"),
            qty_remaining=Decimal("1"),
            unit_landed_cost_rub=Decimal("100"),
        )
        for i in range(10)
    ] + [
        BatchLot(
            "e_last",
            date(2026, 12, 2),
            offer_id="WA-EDGE",
            qty_initial=Decimal("0.000001"),
            qty_remaining=Decimal("0.000001"),
            unit_landed_cost_rub=Decimal("100"),
        )
    ]
    res = resolve_cogs_for_sku(
        [InventoryEvent(date(2026, 12, 5), "wb", "wb-1", "", "WA-EDGE", Decimal("3.000004"))],
        lots,
        method="weighted_avg",
        flat_unit_cost=Decimal("100"),
    )
    assert res.batch_covered_qty == Decimal("3.000004")
    assert res.fallback_qty == Decimal("0")


# ---------------------------------------------------------------------------
# 2. Financing Math Edge Cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("repayment_type", ["bullet_end", "annuity", "differentiated"])
@pytest.mark.parametrize(
    ("principal", "term_months", "annual_rate"),
    [
        (Decimal("100000.00"), 12, Decimal("0")),
        (Decimal("100000.00"), 1, Decimal("0")),
        (Decimal("100000.00"), 1, Decimal("18.5")),
        (Decimal("0.05"), 12, Decimal("12.0")),
        (Decimal("10.00"), 12, Decimal("150.0")),
        (Decimal("99999.99"), 36, Decimal("24.75")),
    ],
)
def test_loan_schedule_edge_cases_are_penny_exact(
    repayment_type: Any,
    principal: Decimal,
    term_months: int,
    annual_rate: Decimal,
) -> None:
    sched = build_repayment_schedule(
        principal_rub=principal,
        received_date=date(2026, 1, 31),
        term_months=term_months,
        annual_rate_pct=annual_rate,
        repayment_type=repayment_type,
    )
    assert len(sched) == term_months
    assert sum((s.principal_payment_rub for s in sched), Decimal("0.00")) == principal
    assert sched[-1].closing_principal_rub == Decimal("0.00")
    if term_months >= 2:
        assert sched[0].due_date == date(2026, 2, 28)
        assert sched[1].due_date == date(2026, 3, 31)
    assert remaining_principal_as_of(sched, date(2026, 1, 31), principal, date(2026, 1, 30)) == (
        Decimal("0.00")
    )
    assert remaining_principal_as_of(sched, date(2026, 1, 31), principal, date(2026, 1, 31)) == (
        principal
    )


# ---------------------------------------------------------------------------
# 3. 1C Import, Partition Changes, Balance Boundaries & Concurrency/Idempotency
# ---------------------------------------------------------------------------


def test_1c_malformed_blocks_cp1251_and_reimport_idempotency(
    challenger_env: tuple[TestClient, _ChallengerCH, Any],
) -> None:
    client, _ch, _set_actor = challenger_env
    headers = {"X-API-Key": "chal-key"}

    bad_1c = (
        "1CClientBankExchange\n"
        "РасчСчет=40702810000000000001\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=101\n"
        "ДатаПоступило=05.12.2026\n"
        "Сумма=15000.50\n"
        "Плательщик=ООО Альфа\n"
        "КонецДокумента\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=102\n"
        "ДатаПоступило=06.12.2026\n"
        "Сумма=NOT_A_NUMBER\n"
        "КонецДокумента\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=103\n"
        "Сумма=5000.00\n"
        "КонецДокумента\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=104\n"
        "ДатаСписано=07.12.2026\n"
        "Сумма=2000.00\n"
    )
    r1 = client.post(
        "/api/v1/cashflow/operations/import", headers=headers, json={"content": bad_1c}
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["detected_format"] == "1c"
    assert d1["imported"] == 1
    assert len(d1["errors"]) == 2

    r_dup = client.post(
        "/api/v1/cashflow/operations/import", headers=headers, json={"content": bad_1c}
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["imported"] == 0
    assert r_dup.json()["skipped_duplicates"] == 1

    cp1251_1c = (
        "1CClientBankExchange\n"
        "РасчСчет=40702810000000000001\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=201\n"
        "ДатаПоступило=08.12.2026\n"
        "ДатаСписано=08.12.2026\n"
        "ПлательщикСчет=40702810000000000001\n"
        "ПолучательСчет=40702810000000000099\n"
        "Получатель=ИП Петров\n"
        "Сумма=3300.00\n"
        "НазначениеПлатежа=Аренда\n"
        "КонецДокумента\n"
    ).encode("cp1251")
    r_cp = client.post(
        "/api/v1/cashflow/operations/import",
        headers=headers,
        json={"file_base64": base64.b64encode(cp1251_1c).decode("ascii"), "filename": "stmt.txt"},
    )
    assert r_cp.status_code == 200
    assert r_cp.json()["imported"] == 1
    assert r_cp.json()["items"][0]["amount_rub"] == -3300.0


def test_patch_date_partition_moves_across_months(
    challenger_env: tuple[TestClient, _ChallengerCH, Any],
) -> None:
    client, ch, _set_actor = challenger_env
    headers = {"X-API-Key": "chal-key"}

    op = client.post(
        "/api/v1/cashflow/operations",
        headers=headers,
        json={"op_date": "2026-12-15", "amount_rub": 1200.0},
    ).json()
    assert (
        client.patch(
            f"/api/v1/cashflow/operations/{op['op_id']}",
            headers=headers,
            json={"op_date": "2027-01-15"},
        ).status_code
        == 200
    )
    assert any(
        "ALTER TABLE fct_cashflow_operation DELETE" in sql and params["old_ym"] == 202612
        for sql, params in ch.commands
    )

    pl = client.post(
        "/api/v1/cashflow/planned",
        headers=headers,
        json={"planned_date": "2026-12-20", "amount_rub": -5000.0},
    ).json()
    assert (
        client.patch(
            f"/api/v1/cashflow/planned/{pl['planned_id']}",
            headers=headers,
            json={"planned_date": "2027-01-20"},
        ).status_code
        == 200
    )
    assert any(
        "ALTER TABLE dim_planned_cashflow DELETE" in sql and params["old_ym"] == 202612
        for sql, params in ch.commands
    )

    batch = client.post(
        "/api/v1/supplies/batches",
        headers=headers,
        json={"offer_id": "SKU-PART", "batch_date": "2026-12-10", "qty_initial": 10},
    ).json()
    assert (
        client.patch(
            f"/api/v1/supplies/batches/{batch['batch_id']}",
            headers=headers,
            json={"batch_date": "2027-01-10", "qty_remaining": 7},
        ).status_code
        == 200
    )
    assert any(
        "ALTER TABLE dim_supply_batch DELETE" in sql and params["old_ym"] == 202612
        for sql, params in ch.commands
    )


def test_balance_as_of_boundaries_and_ym_unclosed_month_split(
    challenger_env: tuple[TestClient, _ChallengerCH, Any],
) -> None:
    client, ch, _set_actor = challenger_env
    headers = {"X-API-Key": "chal-key"}

    ch.mrt_finance_daily.append(
        {
            "day": date(2026, 11, 25),
            "marketplace": "ym",
            "account_id": "ym-1",
            "revenue": 1000.0,
            "net_accrued": 9000.0,
            "payouts": -1000.0,
            "closing_balance": None,
            "for_withdraw": None,
            "ads": 0.0,
            "financing": 0.0,
        }
    )
    bs_nov28 = client.get(
        "/api/v1/balance", headers=headers, params={"as_of": "2026-11-28", "marketplace": "ym"}
    ).json()
    bs_nov30 = client.get(
        "/api/v1/balance", headers=headers, params={"as_of": "2026-11-30", "marketplace": "ym"}
    ).json()
    bs_dec15 = client.get(
        "/api/v1/balance", headers=headers, params={"as_of": "2026-12-15", "marketplace": "ym"}
    ).json()
    assert bs_nov28["assets"]["receivable"]["ym_rub"] == 8000.0
    assert bs_nov30["assets"]["receivable"]["ym_rub"] == 6000.0
    assert bs_dec15["assets"]["receivable"]["ym_rub"] == 14000.0

    acc = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={"name": "Future", "opening_balance_rub": 50000.0, "opening_date": "2026-12-10"},
    ).json()
    client.post(
        "/api/v1/cashflow/loans",
        headers=headers,
        json={
            "counterparty": "Bank",
            "cash_account_id": acc["cash_account_id"],
            "principal_rub": 30000.0,
            "received_date": "2026-12-10",
            "term_months": 6,
            "record_receipt_in_dds": False,
        },
    )
    bs_before = client.get(
        "/api/v1/balance", headers=headers, params={"as_of": "2026-12-09", "headcount": 0}
    ).json()
    bs_on = client.get("/api/v1/balance", headers=headers, params={"as_of": "2026-12-10"}).json()
    assert bs_before["assets"]["cash_rub"] == 0.0
    assert bs_before["liabilities"]["loans_principal_rub"] == 0.0
    assert bs_before["kpis"]["payroll_per_employee_rub"] is None
    assert bs_on["assets"]["cash_rub"] == 50000.0
    assert bs_on["liabilities"]["loans_principal_rub"] == 30000.0


def test_double_sync_payouts_double_bridge_and_cash_gap_suppression(
    challenger_env: tuple[TestClient, _ChallengerCH, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import workers.app.tasks.cashflow as cashflow_worker

    client, ch, _set_actor = challenger_env
    headers = {"X-API-Key": "chal-key"}

    sp1 = client.post(
        "/api/v1/cashflow/sync-payouts",
        headers=headers,
        json={"date_from": "2026-12-01", "date_to": "2026-12-15"},
    ).json()
    sp2 = client.post(
        "/api/v1/cashflow/sync-payouts",
        headers=headers,
        json={"date_from": "2026-12-01", "date_to": "2026-12-15"},
    ).json()
    assert sp1["synced"] == 4
    assert sp2["synced"] == 0
    assert sp2["skipped_existing"] == 4

    def _mock_transport(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/batches"):
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "offer_id": "BRG-1",
                        "marketplace": "*",
                        "cost_price_rub": 250.0,
                        "erp_available_qty": 10.0,
                        "erp_intransit_qty": 5.0,
                        "effective_day": "2026-12-01",
                    }
                ]
            },
        )

    bsvc = BridgeService(ch, Settings(BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True), "org-a")
    br1 = bsvc.pull_batches_from_sklad(transport=httpx.MockTransport(_mock_transport))
    br2 = bsvc.pull_batches_from_sklad(transport=httpx.MockTransport(_mock_transport))
    assert br1["created"] == 2 and br1["updated"] == 0
    assert br2["created"] == 0 and br2["updated"] == 2

    client.post(
        "/api/v1/cashflow/planned",
        headers=headers,
        json={
            "planned_date": (datetime.now(UTC).date() + timedelta(days=3)).isoformat(),
            "amount_rub": -500000.0,
            "category": "rent",
        },
    )
    monkeypatch.setattr(cashflow_worker, "get_ch_client", lambda: ch)
    monkeypatch.setattr(cashflow_worker, "emit_event", lambda *_a, **_k: None)

    w1 = cashflow_worker.check_cash_gaps()
    w2 = cashflow_worker.check_cash_gaps()
    assert w1["tasks_created"] == 1
    assert w2["tasks_created"] == 0 and w2["skipped_dedupe"] == 1

    ch.actionable_tasks[0]["status"] = "dismissed"
    ch.actionable_tasks[0]["resolved_at"] = datetime.now(UTC).replace(microsecond=0) - timedelta(
        days=3
    )
    w3 = cashflow_worker.check_cash_gaps()
    assert w3["tasks_created"] == 0 and w3["skipped_dedupe"] == 1

    ch.actionable_tasks[0]["resolved_at"] = datetime.now(UTC).replace(microsecond=0) - timedelta(
        days=10
    )
    w4 = cashflow_worker.check_cash_gaps()
    assert w4["tasks_created"] == 1


# ---------------------------------------------------------------------------
# 4. Multi-Tenant Isolation (Org A vs Org B)
# ---------------------------------------------------------------------------


def test_multitenant_isolation_across_all_wave3_resources(
    challenger_env: tuple[TestClient, _ChallengerCH, Any],
) -> None:
    client, _ch, set_actor = challenger_env
    headers = {"X-API-Key": "chal-key"}

    # Seed Org B resources
    set_actor(OrgMemberRole.admin, "org-b")
    b_orgb = client.post(
        "/api/v1/supplies/batches",
        headers=headers,
        json={
            "marketplace": "wb",
            "account_id": "wb-b",
            "offer_id": "B-SKU",
            "batch_date": "2026-12-01",
            "qty_initial": 10,
            "purchase_rub": 5000.0,
        },
    ).json()
    acc_orgb = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={"name": "OrgB Bank", "opening_balance_rub": 99999.0},
    ).json()
    op_orgb = client.post(
        "/api/v1/cashflow/operations",
        headers=headers,
        json={
            "cash_account_id": acc_orgb["cash_account_id"],
            "op_date": "2026-12-05",
            "amount_rub": 50000.0,
            "marketplace": "wb",
            "account_id": "wb-b",
        },
    ).json()
    pl_orgb = client.post(
        "/api/v1/cashflow/planned",
        headers=headers,
        json={
            "planned_date": "2026-12-25",
            "amount_rub": -7777.0,
            "marketplace": "wb",
            "account_id": "wb-b",
        },
    ).json()
    loan_orgb = client.post(
        "/api/v1/cashflow/loans",
        headers=headers,
        json={
            "counterparty": "OrgB Bank",
            "cash_account_id": acc_orgb["cash_account_id"],
            "principal_rub": 88888.0,
            "received_date": "2026-12-01",
            "term_months": 3,
        },
    ).json()

    # Switch to Org A and verify total isolation
    set_actor(OrgMemberRole.admin, "org-a")
    assert all(
        x["batch_id"] != b_orgb["batch_id"]
        for x in client.get("/api/v1/supplies/batches", headers=headers).json()["items"]
    )
    assert all(
        x["cash_account_id"] != acc_orgb["cash_account_id"]
        for x in client.get("/api/v1/cashflow/accounts", headers=headers).json()
    )
    assert all(
        x["op_id"] != op_orgb["op_id"]
        for x in client.get("/api/v1/cashflow/operations", headers=headers).json()["items"]
    )
    assert all(
        x["planned_id"] != pl_orgb["planned_id"]
        for x in client.get("/api/v1/cashflow/planned", headers=headers).json()
    )
    assert all(
        x["instrument_id"] != loan_orgb["instrument_id"]
        for x in client.get("/api/v1/cashflow/loans", headers=headers).json()["items"]
    )
    assert (
        client.get(
            f"/api/v1/cashflow/loans/{loan_orgb['instrument_id']}/schedule", headers=headers
        ).status_code
        == 404
    )

    for method, url, body in (
        ("PATCH", f"/api/v1/supplies/batches/{b_orgb['batch_id']}", {"qty_remaining": 1}),
        ("DELETE", f"/api/v1/supplies/batches/{b_orgb['batch_id']}", None),
        ("PATCH", f"/api/v1/cashflow/accounts/{acc_orgb['cash_account_id']}", {"name": "X"}),
        ("DELETE", f"/api/v1/cashflow/accounts/{acc_orgb['cash_account_id']}", None),
        ("PATCH", f"/api/v1/cashflow/operations/{op_orgb['op_id']}", {"amount_rub": 1.0}),
        ("DELETE", f"/api/v1/cashflow/operations/{op_orgb['op_id']}", None),
        ("PATCH", f"/api/v1/cashflow/planned/{pl_orgb['planned_id']}", {"amount_rub": 1.0}),
        ("DELETE", f"/api/v1/cashflow/planned/{pl_orgb['planned_id']}", None),
        ("PATCH", f"/api/v1/cashflow/loans/{loan_orgb['instrument_id']}", {"counterparty": "X"}),
        ("DELETE", f"/api/v1/cashflow/loans/{loan_orgb['instrument_id']}", None),
    ):
        assert client.request(method, url, headers=headers, json=body).status_code == 404

    assert (
        client.post(
            "/api/v1/supplies/batches",
            headers=headers,
            json={
                "marketplace": "wb",
                "account_id": "wb-b",
                "offer_id": "X",
                "batch_date": "2026-12-01",
                "qty_initial": 1,
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/cashflow/operations",
            headers=headers,
            json={
                "op_date": "2026-12-01",
                "amount_rub": 100.0,
                "marketplace": "wb",
                "account_id": "wb-b",
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/cashflow/planned",
            headers=headers,
            json={
                "planned_date": "2026-12-01",
                "amount_rub": -100.0,
                "marketplace": "wb",
                "account_id": "wb-b",
            },
        ).status_code
        == 403
    )
    bs_foreign = client.get(
        "/api/v1/balance", headers=headers, params={"as_of": "2026-12-15", "account_id": "wb-b"}
    ).json()
    assert bs_foreign["assets"]["receivable"]["total_rub"] == 0.0


def test_supply_batch_monotonic_updated_at_and_inactive_deleted_cash_account_filtering(
    challenger_env: tuple[TestClient, _ChallengerCH, Any],
) -> None:
    client, ch, _set_actor = challenger_env
    headers = {"X-API-Key": "chal-key"}

    # 1. SupplyBatchService monotonic updated_at across same-second PATCH and DELETE
    created = client.post(
        "/api/v1/supplies/batches",
        headers=headers,
        json={"offer_id": "SKU-MONO", "batch_date": "2026-12-01", "qty_initial": 10},
    ).json()
    bid = created["batch_id"]
    p1 = client.patch(
        f"/api/v1/supplies/batches/{bid}", headers=headers, json={"qty_remaining": 8}
    ).json()
    p2 = client.patch(
        f"/api/v1/supplies/batches/{bid}", headers=headers, json={"qty_remaining": 6}
    ).json()
    t0 = datetime.fromisoformat(created["updated_at"])
    t1 = datetime.fromisoformat(p1["updated_at"])
    t2 = datetime.fromisoformat(p2["updated_at"])
    assert t1 > t0
    assert t2 > t1
    assert client.delete(f"/api/v1/supplies/batches/{bid}", headers=headers).status_code == 200
    assert ch.batches[bid]["is_deleted"] == 1
    del_ts = ch.batches[bid]["updated_at"]
    assert del_ts > (t2.replace(tzinfo=None) if del_ts.tzinfo is None else t2)

    # 2. Inactive & deleted cash account operations excluded from org-wide DDS/calendar/balance
    active_acc = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={"name": "Active", "opening_balance_rub": 10000.0, "opening_date": "2026-12-01"},
    ).json()
    inactive_acc = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={
            "name": "Inactive",
            "opening_balance_rub": 50000.0,
            "opening_date": "2026-12-01",
            "is_active": False,
        },
    ).json()
    deleted_acc = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={"name": "ToDelete", "opening_balance_rub": 70000.0, "opening_date": "2026-12-01"},
    ).json()

    client.post(
        "/api/v1/cashflow/operations",
        headers=headers,
        json={
            "cash_account_id": active_acc["cash_account_id"],
            "op_date": "2026-12-05",
            "amount_rub": 2000.0,
        },
    )
    client.post(
        "/api/v1/cashflow/operations",
        headers=headers,
        json={
            "cash_account_id": inactive_acc["cash_account_id"],
            "op_date": "2026-12-05",
            "amount_rub": 9000.0,
        },
    )
    client.post(
        "/api/v1/cashflow/operations",
        headers=headers,
        json={
            "cash_account_id": deleted_acc["cash_account_id"],
            "op_date": "2026-12-05",
            "amount_rub": 11000.0,
        },
    )
    assert (
        client.delete(
            f"/api/v1/cashflow/accounts/{deleted_acc['cash_account_id']}", headers=headers
        ).status_code
        == 200
    )

    ops_all = client.get("/api/v1/cashflow/operations", headers=headers).json()
    mon_all = client.get(
        "/api/v1/cashflow/monthly",
        headers=headers,
        params={"date_from": "2026-12-01", "date_to": "2026-12-31"},
    ).json()
    cal_all = client.get(
        "/api/v1/cashflow/calendar",
        headers=headers,
        params={"horizon_days": 30, "as_of_date": "2026-12-10"},
    ).json()
    assert len(ops_all["items"]) == 1
    assert ops_all["closing_cash_rub"] == 12000.0
    assert mon_all["totals"]["closing_cash_rub"] == 12000.0
    assert cal_all["starting_cash_rub"] == 12000.0
