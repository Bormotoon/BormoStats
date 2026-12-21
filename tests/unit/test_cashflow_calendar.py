"""Unit tests for Cashflow (DDS), payout sync, statement import, calendar & cash-gap worker."""

from __future__ import annotations

import base64
import io
import zipfile
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from app.api.v1 import cashflow as cashflow_api
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.deps import get_ch_client, get_query_cache
from app.models.cashflow import (
    CashAccountCreate,
    CashflowImportRequest,
    CashflowOperationCreate,
    CashflowOperationUpdate,
    FinancingInstrumentCreate,
    PlannedCashflowCreate,
    PlannedCashflowUpdate,
    SyncPayoutsRequest,
)
from app.models.organization import OrgMemberRole
from app.services.cashflow_service import CashflowService, _build_xlsx_stdlib
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fakes import FakeClickHouse


def _build_in_memory_ch() -> FakeClickHouse:
    """Stateful ClickHouse fake supporting dim_cash_account, fct_cashflow_operation,
    dim_planned_cashflow, dim_financing_instrument, and dim_actionable_task."""
    ch = FakeClickHouse()
    accounts: dict[str, dict[str, Any]] = {}
    operations: dict[tuple[str, int], dict[str, Any]] = {}
    planned: dict[tuple[str, int], dict[str, Any]] = {}
    loans: dict[str, dict[str, Any]] = {}
    tasks: dict[str, dict[str, Any]] = {}

    def _to_ym(d: date | str) -> int:
        dt = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
        return dt.year * 100 + dt.month

    orig_command = ch.command

    def command_handler(sql: str, parameters: dict[str, Any] | None = None, **kw: Any) -> None:
        orig_command(sql, parameters, **kw)
        p = dict(parameters or {})
        if "INSERT INTO dim_cash_account" in sql:
            accounts[str(p["cash_account_id"])] = dict(p)
        elif "INSERT INTO fct_cashflow_operation" in sql:
            operations[(str(p["op_id"]), _to_ym(p["op_date"]))] = dict(p)
        elif "ALTER TABLE fct_cashflow_operation DELETE" in sql:
            op_id = str(p["op_id"])
            old_ym = int(p["old_ym"])
            operations.pop((op_id, old_ym), None)
        elif "INSERT INTO dim_planned_cashflow" in sql:
            planned[(str(p["planned_id"]), _to_ym(p["planned_date"]))] = dict(p)
        elif "ALTER TABLE dim_planned_cashflow DELETE" in sql:
            pid = str(p["pid"])
            old_ym = int(p["old_ym"])
            planned.pop((pid, old_ym), None)
        elif "INSERT INTO dim_financing_instrument" in sql:
            loans[str(p["instrument_id"])] = dict(p)
        elif "INSERT INTO dim_actionable_task" in sql:
            tasks[str(p["task_id"])] = dict(p)

    ch.command = command_handler  # type: ignore[method-assign]

    def _accounts_responder(sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM dim_cash_account" not in sql:
            return None
        oid = params.get("oid")
        return [
            r
            for r in accounts.values()
            if r["organization_id"] == oid and int(r.get("is_deleted", 0)) == 0
        ]

    def _ops_responder(sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM fct_cashflow_operation" not in sql:
            return None
        oid = params.get("oid")
        rows = [
            r
            for r in operations.values()
            if r["organization_id"] == oid and int(r.get("is_deleted", 0)) == 0
        ]
        if "SELECT cash_account_id, sum(amount_rub) AS net_amount" in sql:
            as_of = params.get("as_of")
            sums: dict[str, float] = {}
            for r in rows:
                if as_of is not None and r["op_date"] > as_of:
                    continue
                cid = str(r["cash_account_id"])
                sums[cid] = sums.get(cid, 0.0) + float(r["amount_rub"])
            return [{"cash_account_id": k, "net_amount": v} for k, v in sums.items()]
        if "SELECT DISTINCT external_ref" in sql:
            return [{"external_ref": r["external_ref"]} for r in rows if r.get("external_ref")]
        if "op_id = {op_id:String}" in sql:
            return [r for r in rows if r["op_id"] == params["op_id"]]
        if "cash_account_id = {cid:String}" in sql:
            rows = [r for r in rows if r["cash_account_id"] == params["cid"]]
        if "category_group = {cg:String}" in sql:
            rows = [r for r in rows if r["category_group"] == params["cg"]]
        if "marketplace = {mp:String}" in sql:
            rows = [r for r in rows if r["marketplace"] == params["mp"]]
        if "account_id = {aid:String}" in sql:
            rows = [r for r in rows if r["account_id"] == params["aid"]]
        if "source = {src:String}" in sql:
            rows = [r for r in rows if r["source"] == params["src"]]
        return sorted(rows, key=lambda r: (r["op_date"], r["op_id"]), reverse=True)

    def _planned_responder(sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM dim_planned_cashflow" not in sql:
            return None
        oid = params.get("oid")
        rows = [
            r
            for r in planned.values()
            if r["organization_id"] == oid and int(r.get("is_deleted", 0)) == 0
        ]
        if "planned_id = {pid:String}" in sql:
            return [r for r in rows if r["planned_id"] == params["pid"]]
        if "status = {st:String}" in sql:
            rows = [r for r in rows if r["status"] == params["st"]]
        return sorted(rows, key=lambda r: r["planned_date"])

    def _loans_responder(sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM dim_financing_instrument" not in sql:
            return None
        oid = params.get("oid")
        rows = [
            r
            for r in loans.values()
            if r["organization_id"] == oid and int(r.get("is_deleted", 0)) == 0
        ]
        if "instrument_id = {iid:String}" in sql:
            return [r for r in rows if r["instrument_id"] == params["iid"]]
        return rows

    def _tasks_responder(sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM dim_actionable_task" not in sql:
            return None
        oid = params.get("oid")
        active = set(params.get("active") or ())
        return [
            {"dedupe_key": r["dedupe_key"]}
            for r in tasks.values()
            if r["organization_id"] == oid and r.get("dedupe_key") and r.get("status") in active
        ]

    ch.responders.extend(
        [
            _accounts_responder,
            _ops_responder,
            _planned_responder,
            _loans_responder,
            _tasks_responder,
        ]
    )
    ch._state = {  # type: ignore[attr-defined]
        "accounts": accounts,
        "operations": operations,
        "planned": planned,
        "loans": loans,
        "tasks": tasks,
    }
    return ch


def test_dds_reconciliation_operations_and_monthly() -> None:
    ch = _build_in_memory_ch()
    svc = CashflowService(ch, "org-1")

    acc = svc.create_account(
        CashAccountCreate(
            name="Расчётный счёт",
            kind="bank",
            opening_balance_rub=10000.00,
            opening_date=date(2026, 9, 1),
        )
    )
    # Pre-period operation (September) -> adds to October opening_cash
    svc.create_operation(
        CashflowOperationCreate(
            cash_account_id=acc.cash_account_id,
            op_date=date(2026, 9, 25),
            amount_rub=2500.55,
            category_group="operating",
            category="mp_payout",
            marketplace="wb",
        )
    )
    # October operations across all 3 activity groups + all 3 marketplaces
    svc.create_operation(
        CashflowOperationCreate(
            cash_account_id=acc.cash_account_id,
            op_date=date(2026, 10, 5),
            amount_rub=40000.33,
            category_group="operating",
            category="mp_payout",
            marketplace="ozon",
        )
    )
    svc.create_operation(
        CashflowOperationCreate(
            cash_account_id=acc.cash_account_id,
            op_date=date(2026, 10, 12),
            amount_rub=-15000.12,
            category_group="operating",
            category="cogs_purchase",
            marketplace="ym",
        )
    )
    svc.create_operation(
        CashflowOperationCreate(
            cash_account_id=acc.cash_account_id,
            op_date=date(2026, 10, 18),
            amount_rub=-5000.00,
            category_group="investing",
            category="equipment",
        )
    )
    svc.create_operation(
        CashflowOperationCreate(
            cash_account_id=acc.cash_account_id,
            op_date=date(2026, 10, 20),
            amount_rub=20000.00,
            category_group="financing",
            category="loan_receipt",
        )
    )

    ops_oct = svc.list_operations(date_from=date(2026, 10, 1), date_to=date(2026, 10, 31))
    assert ops_oct.reconciliation_ok is True
    assert Decimal(str(ops_oct.opening_cash_rub)) == Decimal("12500.55")
    assert Decimal(str(ops_oct.total_inflows_rub)) == Decimal("60000.33")
    assert Decimal(str(ops_oct.total_outflows_rub)) == Decimal("20000.12")
    assert Decimal(str(ops_oct.closing_cash_rub)) == Decimal("52500.76")
    assert Decimal(str(ops_oct.opening_cash_rub)) + Decimal(
        str(ops_oct.total_inflows_rub)
    ) - Decimal(str(ops_oct.total_outflows_rub)) == Decimal(str(ops_oct.closing_cash_rub))

    monthly = svc.get_monthly(date_from=date(2026, 9, 1), date_to=date(2026, 11, 30))
    assert [m.month for m in monthly.months] == ["2026-09", "2026-10", "2026-11"]
    for m in [*monthly.months, monthly.totals]:
        assert m.reconciliation_ok is True
        assert Decimal(str(m.opening_cash_rub)) + Decimal(str(m.total_inflows_rub)) - Decimal(
            str(m.total_outflows_rub)
        ) == Decimal(str(m.closing_cash_rub))
    assert monthly.months[0].closing_cash_rub == monthly.months[1].opening_cash_rub
    assert monthly.months[1].closing_cash_rub == monthly.months[2].opening_cash_rub
    assert monthly.totals.closing_cash_rub == 52500.76
    assert monthly.months[1].by_marketplace["ozon"] == 40000.33
    assert monthly.months[1].by_marketplace["ym"] == -15000.12


def test_patch_across_months_deletes_old_partition_with_mutations_sync() -> None:
    ch = _build_in_memory_ch()
    svc = CashflowService(ch, "org-1")

    op = svc.create_operation(
        CashflowOperationCreate(
            op_date=date(2026, 10, 15),
            amount_rub=1200.0,
            category="other",
        )
    )
    updated_op = svc.update_operation(
        op.op_id,
        CashflowOperationUpdate(op_date=date(2026, 11, 2), amount_rub=1500.0),
    )
    assert updated_op is not None
    assert updated_op.op_date == date(2026, 11, 2)
    del_cmds = ch.commands_matching("ALTER TABLE fct_cashflow_operation DELETE")
    assert len(del_cmds) == 1
    assert del_cmds[0][1]["old_ym"] == 202610
    # Ensure old partition row is no longer present in state
    assert len(svc.list_operations().items) == 1

    pl = svc.create_planned(
        PlannedCashflowCreate(
            planned_date=date(2026, 10, 20),
            amount_rub=-3000.0,
            category="rent",
        )
    )
    updated_pl = svc.update_planned(
        pl.planned_id,
        PlannedCashflowUpdate(planned_date=date(2026, 12, 5)),
    )
    assert updated_pl is not None
    assert updated_pl.planned_date == date(2026, 12, 5)
    pl_del_cmds = ch.commands_matching("ALTER TABLE dim_planned_cashflow DELETE")
    assert len(pl_del_cmds) == 1
    assert pl_del_cmds[0][1]["old_ym"] == 202610
    assert len(svc.list_planned()) == 1


def test_import_csv_xlsx_and_1c_with_dedup() -> None:
    ch = _build_in_memory_ch()
    svc = CashflowService(ch, "org-1")

    # 1. CSV semicolon (RU headers)
    csv_ru = (
        "Дата;Сумма;Группа;Статья;Контрагент;Площадка;Комментарий\n"
        "15.10.2026;25000,50;Операционная;Выплата;Ozon;ozon;Перечисление по договору\n"
        "16.10.2026;-8000,00;Операционная;Закупка;Поставщик А;;Закупка партии\n"
    )
    res_csv = svc.import_operations(CashflowImportRequest(content=csv_ru, cash_account_id="main"))
    assert res_csv.detected_format == "csv"
    assert res_csv.imported == 2
    assert res_csv.skipped_duplicates == 0

    # Re-import same CSV -> skipped via deterministic external_ref
    res_csv_dup = svc.import_operations(
        CashflowImportRequest(content=csv_ru, cash_account_id="main")
    )
    assert res_csv_dup.imported == 0
    assert res_csv_dup.skipped_duplicates == 2

    # 2. XLSX (base64 via common/xlsx_reader.py)
    xlsx_bytes = _build_xlsx_stdlib(
        [
            (
                "Выписка",
                [
                    ["date", "amount", "category_group", "category", "counterparty", "comment"],
                    ["2026-10-18", 12345.67, "operating", "mp_payout", "Яндекс Маркет", "Выплата"],
                    ["2026-10-19", -4000.0, "operating", "logistics", "СДЭК", "Доставка"],
                ],
            )
        ]
    )
    res_xlsx = svc.import_operations(
        CashflowImportRequest(
            file_base64=base64.b64encode(xlsx_bytes).decode("ascii"),
            filename="statement.xlsx",
            cash_account_id="main",
        )
    )
    assert res_xlsx.detected_format == "xlsx"
    assert res_xlsx.imported == 2
    assert res_xlsx.skipped_duplicates == 0

    # Re-import XLSX -> deduplicated
    res_xlsx_dup = svc.import_operations(
        CashflowImportRequest(
            file_base64=base64.b64encode(xlsx_bytes).decode("ascii"),
            filename="statement.xlsx",
        )
    )
    assert res_xlsx_dup.imported == 0
    assert res_xlsx_dup.skipped_duplicates == 2

    # 3. 1CClientBankExchange (.txt)
    txt_1c = (
        "1CClientBankExchange\n"
        "ВерсияФормата=1.03\n"
        "РасчСчет=40702810000000000001\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=101\n"
        "Дата=20.10.2026\n"
        "Сумма=50000.00\n"
        "ДатаПоступило=20.10.2026\n"
        "Плательщик=ООО Вайлдберриз\n"
        "НазначениеПлатежа=Выплата по реализации\n"
        "КонецДокумента\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=102\n"
        "Дата=21.10.2026\n"
        "Сумма=12000.00\n"
        "ДатаСписано=21.10.2026\n"
        "Получатель=ИФНС России\n"
        "НазначениеПлатежа=Уплата налога УСН\n"
        "КонецДокумента\n"
        "КонецФайла\n"
    )
    res_1c = svc.import_operations(CashflowImportRequest(content=txt_1c, cash_account_id="main"))
    assert res_1c.detected_format == "1c"
    assert res_1c.imported == 2
    assert res_1c.items[0].amount_rub == 50000.00
    assert res_1c.items[1].amount_rub == -12000.00

    res_1c_dup = svc.import_operations(
        CashflowImportRequest(content=txt_1c, cash_account_id="main")
    )
    assert res_1c_dup.imported == 0
    assert res_1c_dup.skipped_duplicates == 2


def test_sync_payouts_sign_conversion_ym_dedup_and_wb_honesty() -> None:
    ch = _build_in_memory_ch()

    def _acct_scope_check(sql: str, params: dict[str, Any]) -> None:
        if (
            "raw_ozon_finance_balance" in sql
            or "raw_ym_finance" in sql
            or "mrt_finance_daily" in sql
        ):
            assert "dim_account FINAL" in sql
            assert params["oid"] == "org-1"

    ch.on("SELECT count() FROM dim_account FINAL", [{"cnt": 1}])
    ch.on(
        "ORDER BY marketplace, account_id",
        [
            {"marketplace": "wb", "account_id": "wb-1"},
            {"marketplace": "ozon", "account_id": "oz-1"},
            {"marketplace": "ym", "account_id": "ym-1"},
        ],
    )
    ch.responders.append(
        lambda sql, params: (
            [{"cnt": 0}]
            if "FROM system.tables" in sql and params.get("tbl") == "raw_ym_bank_orders"
            else None
        )
    )
    ch.responders.append(
        lambda sql, params: (
            _acct_scope_check(sql, params)
            or [
                {"account_id": "oz-1", "day": date(2026, 10, 10), "payouts": -25000.40},
                {"account_id": "oz-1", "day": date(2026, 10, 11), "payouts": 0.0},
            ]
            if "FROM raw_ozon_finance_balance" in sql
            else None
        )
    )
    ch.responders.append(
        lambda sql, params: (
            _acct_scope_check(sql, params)
            or [
                {
                    "account_id": "ym-1",
                    "bo_date": date(2026, 10, 12),
                    "bank_order_id": "137666",
                    "amt": -13118.47,
                }
            ]
            if "FROM raw_ym_finance" in sql
            else None
        )
    )

    def _mart_responder(sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM mrt_finance_daily" not in sql:
            return None
        _acct_scope_check(sql, params)
        if "marketplace = 'ozon'" in sql:
            # 2026-10-10 already covered by raw_ozon_finance_balance; 2026-10-13 is fallback
            return [
                {"account_id": "oz-1", "day": date(2026, 10, 10), "payouts": -25000.40},
                {"account_id": "oz-1", "day": date(2026, 10, 13), "payouts": -4500.00},
            ]
        if "marketplace = 'ym'" in sql:
            # 2026-10-12 already covered by bank_order_id 137666 -> must be skipped!
            return [
                {"account_id": "ym-1", "day": date(2026, 10, 12), "payouts": -13118.47},
                {"account_id": "ym-1", "day": date(2026, 10, 14), "payouts": -2000.00},
            ]
        if "marketplace = 'wb'" in sql:
            # WB has NULL payouts -> return empty list from `payouts IS NOT NULL AND payouts != 0`
            return []
        return []

    ch.responders.append(_mart_responder)

    svc = CashflowService(ch, "org-1")
    res = svc.sync_payouts(
        SyncPayoutsRequest(date_from=date(2026, 10, 1), date_to=date(2026, 10, 31))
    )

    assert res.synced == 4
    assert res.skipped_existing == 0
    assert res.by_marketplace["ozon"].synced == 2
    assert res.by_marketplace["ozon"].total_amount_rub == 29500.40
    assert res.by_marketplace["ym"].synced == 2
    assert res.by_marketplace["ym"].total_amount_rub == 15118.47
    assert res.by_marketplace["wb"].synced == 0
    assert res.by_marketplace["wb"].status == "no_direct_payout_feed"
    assert "не передаёт" in res.by_marketplace["wb"].note

    # All synced operations MUST be positive inflows!
    ops = svc.list_operations().items
    assert len(ops) == 4
    assert all(op.amount_rub > 0 for op in ops)
    assert all(op.source == "mp_auto_payout" for op in ops)

    # Second run deduplicates all 4
    res2 = svc.sync_payouts(
        SyncPayoutsRequest(date_from=date(2026, 10, 1), date_to=date(2026, 10, 31))
    )
    assert res2.synced == 0
    assert res2.skipped_existing == 4


def test_calendar_recurrences_loans_cash_gaps_and_xlsx_export() -> None:
    ch = _build_in_memory_ch()
    svc = CashflowService(ch, "org-1")

    acc = svc.create_account(
        CashAccountCreate(
            name="Основной",
            opening_balance_rub=50000.00,
            opening_date=date(2026, 10, 1),
        )
    )
    # Loan of 120,000 received on 2026-09-15 -> first installment due 2026-10-15
    loan = svc.create_loan(
        FinancingInstrumentCreate(
            kind="loan",
            counterparty="Банк Альфа",
            cash_account_id=acc.cash_account_id,
            principal_rub=120000.00,
            received_date=date(2026, 9, 15),
            term_months=12,
            annual_rate_pct=12.0,
            repayment_type="differentiated",
            record_receipt_in_dds=False,
        )
    )
    sched = svc.get_loan_schedule(loan.instrument_id)
    assert sched is not None
    assert len(sched.schedule) == 12
    assert sched.schedule[0].due_date == date(2026, 10, 15)
    assert sched.schedule[0].total_payment_rub == 11200.00  # 10,000 principal + 1,200 interest

    # Weekly planned expense of 15,000 starting 2026-10-05 + monthly rent 35,000 on 2026-10-20
    svc.create_planned(
        PlannedCashflowCreate(
            cash_account_id=acc.cash_account_id,
            planned_date=date(2026, 10, 5),
            amount_rub=-15000.00,
            category="suppliers",
            counterparty="Поставщик 1",
            recurrence="weekly",
        )
    )
    svc.create_planned(
        PlannedCashflowCreate(
            cash_account_id=acc.cash_account_id,
            planned_date=date(2026, 10, 20),
            amount_rub=-35000.00,
            category="rent",
            counterparty="Арендодатель",
            recurrence="monthly",
        )
    )

    cal30 = svc.get_calendar(horizon_days=30, as_of_date=date(2026, 10, 1))
    assert cal30.horizon_days == 30
    assert len(cal30.daily_projection) == 31
    assert cal30.starting_cash_rub == 50000.00
    assert cal30.has_cash_gap is True
    assert len(cal30.cash_gaps) >= 1
    assert cal30.min_projected_cash_rub < 0.0

    cal60 = svc.get_calendar(horizon_days=60, as_of_date=date(2026, 10, 1))
    assert len(cal60.daily_projection) == 61
    cal90 = svc.get_calendar(horizon_days=90, as_of_date=date(2026, 10, 1))
    assert len(cal90.daily_projection) == 91

    # Export multi-sheet XLSX and verify all 4 sheet titles
    xlsx_payload = svc.export_xlsx(date_from=date(2026, 10, 1), date_to=date(2026, 10, 31))
    with zipfile.ZipFile(io.BytesIO(xlsx_payload)) as zf:
        wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
        for expected_sheet in (
            "ДДС по месяцам",
            "Журнал операций",
            "Платёжный календарь",
            "Займы и инвестиции",
        ):
            assert expected_sheet in wb_xml
        # Zero WB-specific leakage in generic workbook
        all_xml = "".join(
            zf.read(n).decode("utf-8", errors="ignore") for n in zf.namelist() if n.endswith(".xml")
        )
        assert "СПП WB" not in all_xml
        assert "штрафы ВБ" not in all_xml


def _make_cashflow_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(cashflow_api.router, prefix="/api/v1")
    return app


@pytest.fixture
def cashflow_client() -> Iterator[tuple[TestClient, FakeClickHouse]]:
    app = _make_cashflow_test_app()
    ch = _build_in_memory_ch()
    app.dependency_overrides[get_ch_client] = lambda: ch
    app.dependency_overrides[get_query_cache] = lambda: None
    try:
        with TestClient(app) as client:
            yield client, ch
    finally:
        app.dependency_overrides.clear()


def _ctx(role: OrgMemberRole) -> AuthContext:
    return AuthContext(
        principal_id="u-1",
        organization_id="org-1",
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role],
    )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/cashflow/accounts"),
        ("POST", "/api/v1/cashflow/accounts"),
        ("PATCH", "/api/v1/cashflow/accounts/x1"),
        ("DELETE", "/api/v1/cashflow/accounts/x1"),
        ("GET", "/api/v1/cashflow/operations"),
        ("POST", "/api/v1/cashflow/operations"),
        ("PATCH", "/api/v1/cashflow/operations/x1"),
        ("DELETE", "/api/v1/cashflow/operations/x1"),
        ("POST", "/api/v1/cashflow/operations/import"),
        ("GET", "/api/v1/cashflow/monthly"),
        ("POST", "/api/v1/cashflow/sync-payouts"),
        ("GET", "/api/v1/cashflow/planned"),
        ("POST", "/api/v1/cashflow/planned"),
        ("PATCH", "/api/v1/cashflow/planned/x1"),
        ("DELETE", "/api/v1/cashflow/planned/x1"),
        ("GET", "/api/v1/cashflow/calendar"),
        ("GET", "/api/v1/cashflow/loans"),
        ("GET", "/api/v1/cashflow/loans/x1/schedule"),
        ("POST", "/api/v1/cashflow/loans"),
        ("PATCH", "/api/v1/cashflow/loans/x1"),
        ("DELETE", "/api/v1/cashflow/loans/x1"),
        ("GET", "/api/v1/cashflow/export.xlsx"),
    ],
)
def test_cashflow_rbac_and_401_precedence(
    cashflow_client: tuple[TestClient, FakeClickHouse],
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
) -> None:
    import app.core.auth as auth_module

    client, _ch = cashflow_client

    # 1. Missing credentials -> 401 BEFORE body validation
    r_anon = client.request(method, path, json={})
    assert r_anon.status_code == 401

    # 2. Invalid key -> 401 BEFORE body validation
    r_bad = client.request(method, path, json={}, headers={"X-API-Key": "invalid-key"})
    assert r_bad.status_code == 401

    # 3. Viewer, Analyst, Manager -> 403
    for denied_role in (OrgMemberRole.viewer, OrgMemberRole.analyst, OrgMemberRole.manager):
        monkeypatch.setattr(
            auth_module,
            "resolve_auth_context",
            lambda *_a, _role=denied_role, **_k: _ctx(_role),
        )
        r_denied = client.request(method, path, json={}, headers={"X-API-Key": "user-key"})
        assert r_denied.status_code == 403, (denied_role, method, path, r_denied.text)


def test_cashflow_admin_and_owner_allowed(
    cashflow_client: tuple[TestClient, FakeClickHouse],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.core.auth as auth_module

    client, _ch = cashflow_client
    for allowed_role in (OrgMemberRole.admin, OrgMemberRole.owner):
        monkeypatch.setattr(
            auth_module,
            "resolve_auth_context",
            lambda *_a, _role=allowed_role, **_k: _ctx(_role),
        )
        res = client.post(
            "/api/v1/cashflow/loans",
            headers={"X-API-Key": "user-key"},
            json={
                "kind": "loan",
                "counterparty": "Сбербанк",
                "principal_rub": 500000.0,
                "received_date": "2026-10-01",
                "term_months": 12,
                "annual_rate_pct": 18.0,
                "repayment_type": "annuity",
                "record_receipt_in_dds": True,
            },
        )
        assert res.status_code == 201
        loan_id = res.json()["instrument_id"]
        assert (
            client.get("/api/v1/cashflow/loans", headers={"X-API-Key": "user-key"}).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/cashflow/loans/{loan_id}/schedule",
                headers={"X-API-Key": "user-key"},
            ).status_code
            == 200
        )


def test_check_cash_gaps_worker_task_idempotent_and_telegram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import workers.app.tasks.cashflow as cf_task

    ch = _build_in_memory_ch()
    ch.on("FROM dim_organization FINAL", [{"organization_id": "org-1"}])

    svc = CashflowService(ch, "org-1")
    svc.create_account(
        CashAccountCreate(
            name="Основной",
            opening_balance_rub=1000.0,
            opening_date=date.today(),
        )
    )
    svc.create_planned(
        PlannedCashflowCreate(
            planned_date=date.today(),
            amount_rub=-5000.0,
            category="rent",
            counterparty="Аренда",
        )
    )

    sent_messages: list[tuple[str, str]] = []

    class FakeTelegram:
        def __init__(self, bot_token: str, chat_id: str, **_kw: Any) -> None:
            self.enabled = bool(bot_token and chat_id)

        def execute(self, rule_name: str, _payload: dict[str, Any], message: str) -> None:
            sent_messages.append((rule_name, message))

        def close(self) -> None:
            return None

    emitted: list[tuple[str, str]] = []
    logged_runs: list[tuple[str, str, int]] = []

    monkeypatch.setenv("TG_BOT_TOKEN", "bot-tok")
    monkeypatch.setenv("TG_CHAT_ID", "chat-123")
    monkeypatch.setattr(cf_task, "get_ch_client", lambda: ch)
    monkeypatch.setattr(cf_task, "TelegramAction", FakeTelegram)
    monkeypatch.setattr(cf_task, "emit_event", lambda org, ev, _p: emitted.append((org, ev)))
    monkeypatch.setattr(
        cf_task,
        "log_task_run",
        lambda _ch, name, _rid, _st, status, rows, _msg, **_kw: logged_runs.append(
            (name, status, rows)
        ),
    )

    # First run creates 1 actionable task + 1 Telegram alert
    res1 = cf_task.check_cash_gaps()
    assert res1["status"] == "success"
    assert res1["tasks_created"] == 1
    assert res1["telegram_sent"] == 1
    assert len(sent_messages) == 1
    assert sent_messages[0][0] == "cash_gap"
    assert len(emitted) == 1
    assert emitted[0] == ("org-1", "insight.created")
    assert logged_runs[-1] == ("tasks.cashflow.check_cash_gaps", "success", 1)

    # Second run is idempotent -> skipped via dedupe_key, no duplicate task or TG spam
    res2 = cf_task.check_cash_gaps()
    assert res2["tasks_created"] == 0
    assert res2["skipped_dedupe"] == 1
    assert len(sent_messages) == 1
